"""Task documentation in the generated task catalog."""

import ast
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from qdash.api.lib.backend_manifest import list_registered_backend_manifests
from qdash.api.lib.task_catalog import (
    build_task_catalog,
    bundled_task_directories,
    bundled_task_modules,
    load_bundled_task_catalog,
)
from qdash.plugin_sdk import BaseTask, TaskDocumentation

ROOT = Path(__file__).resolve().parents[2]


def test_workspace_plugin_manifests_name_their_bundled_task_packages() -> None:
    assert bundled_task_modules() == {
        "qubex": "qdash_qubex.tasks",
        "qubex_emulator": "qdash_qubex_emulator.tasks",
    }
    assert bundled_task_directories() == {
        "qubex": ROOT / "plugins/qdash-qubex/src/qdash_qubex/tasks",
        "qubex_emulator": ROOT / "plugins/qdash-qubex-emulator/src/qdash_qubex_emulator/tasks",
    }


@pytest.mark.parametrize(
    ("modules", "directories"),
    [({}, {}), ({"lab": "lab.tasks"}, {})],
)
def test_generator_refuses_to_run_without_the_bundled_packages(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    modules: dict[str, str],
    directories: dict[str, Path],
) -> None:
    spec = importlib.util.spec_from_file_location(
        "generate_task_catalog_probe", ROOT / "scripts/generate_task_catalog.py"
    )
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "bundled_task_modules", lambda: modules)
    monkeypatch.setattr(script, "bundled_task_directories", lambda: directories)
    monkeypatch.setattr(sys, "argv", ["generate"])

    written: list[Path] = []
    monkeypatch.setattr(script, "bundled_task_catalog_paths", lambda: {"lab": tmp_path / "c.json"})
    monkeypatch.setattr(Path, "write_text", lambda path, *_args, **_kwargs: written.append(path))

    with pytest.raises(SystemExit, match="Cannot locate the bundled task packages"):
        script.main()

    assert written == []


def test_build_catalog_refuses_unreadable_documentation(tmp_path: Path) -> None:
    backend_dir = tmp_path / "qubex"
    backend_dir.mkdir()
    (backend_dir / "task.py").write_text(
        "class Task:\n"
        '    name = "Task"\n'
        '    task_type = "qubit"\n'
        "    documentation = TaskDocumentation(description=DESCRIPTION)\n",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match=r"task\.py:Task: TaskDocumentation\.description"):
        build_task_catalog(tmp_path)


def test_static_documentation_matches_the_runtime_declaration() -> None:
    import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks

    catalog = build_task_catalog(ROOT / "src/qdash/workflow/calibtasks", bundled_task_directories())
    entries = {task["name"]: task for task in catalog["backends"]["qubex"]}

    documented = {
        name: cls
        for name, cls in BaseTask.registry["qubex"].items()
        if cls.documentation is not None
    }
    assert {"CheckChevron", "CheckRabi", "CheckRamsey", "CheckT1"} <= documented.keys()
    for name, cls in documented.items():
        assert cls.documentation is not None
        assert entries[name]["documentation"] == cls.documentation.model_dump(mode="json")
        assert entries[name]["description"] == cls.documentation.description


def test_static_parameters_match_the_runtime_declaration() -> None:
    import qdash_qubex.tasks  # noqa: F401 - registers the qubex tasks

    catalog = build_task_catalog(ROOT / "src/qdash/workflow/calibtasks", bundled_task_directories())
    entries = {task["name"]: task for task in catalog["backends"]["qubex"]}

    mismatches: list[str] = []
    for name, cls in BaseTask.registry["qubex"].items():
        if not cls.__module__.startswith("qdash_qubex.tasks."):
            continue  # registered by another test module
        entry = entries[name]
        static_inputs = entry["input_parameters"]
        assert isinstance(static_inputs, dict)
        assert entry["output_parameters"] == list(cls.output_spec), name
        assert static_inputs.keys() == cls.input_spec.keys(), name
        for key, metadata in static_inputs.items():
            runtime = cls.input_spec[key].model_dump(mode="json")
            runtime["default_value"] = runtime.pop("default")
            for field, value in metadata.items():
                expected = list(value) if isinstance(value, tuple) else value
                if runtime[field] != expected:
                    mismatches.append(f"{name}.{key}.{field}: {expected!r} != {runtime[field]!r}")
    assert mismatches == []


# Task names used by templates, step defaults, and the pi-qdash calibration skills must carry
# documentation in the packaged catalog that the API serves.
TEMPLATE_DIR = ROOT / "src/qdash/workflow/templates"
SKILL_DIR = ROOT / "packages/pi-qdash/skills"


def _template_dirs() -> list[Path]:
    """The core template directory and every directory a backend plugin contributes."""
    plugin_dirs = (
        manifest.resolve_flow_templates_dir()
        for manifest in list_registered_backend_manifests().values()
    )
    return [TEMPLATE_DIR, *(path for path in plugin_dirs if path is not None)]


def _packaged_catalog() -> dict[str, dict[str, Any]]:
    """Packaged catalog entries keyed by task name; fake entries fill qubex gaps."""
    backends = load_bundled_task_catalog()["backends"]
    entries: dict[str, dict[str, Any]] = {}
    for backend in ("qubex_emulator", "qubex"):
        entries.update({str(task["name"]): task for task in backends[backend]})
    return entries


def _template_task_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        name = (
            function.id
            if isinstance(function, ast.Name)
            else (function.attr if isinstance(function, ast.Attribute) else None)
        )
        if name != "TaskCall":
            continue
        task_name = next((kw.value for kw in node.keywords if kw.arg == "name"), None)
        assert isinstance(task_name, ast.Constant) and isinstance(task_name.value, str), (
            "Template TaskCall must declare a literal name for coverage verification"
        )
        names.add(task_name.value)
    return names


def _used_task_names() -> set[str]:
    from qdash.datamodel.calibration_pipeline import (
        BRINGUP_TASKS,
        CHECK_1Q_TASKS,
        CONFIGURE_ALL_CALL,
        FULL_1Q_TASKS,
        FULL_2Q_TASKS,
    )

    defaults = [*BRINGUP_TASKS, *CHECK_1Q_TASKS, *FULL_1Q_TASKS, *FULL_2Q_TASKS]
    # Configure is a TaskCall a step lists, and ConfigureAll the call of its own step.
    names = {call.name for call in defaults} | {"Configure", CONFIGURE_ALL_CALL.name}
    for template_dir in _template_dirs():
        for path in template_dir.glob("*.py"):
            names |= _template_task_names(path.read_text(encoding="utf-8"))
    words: set[str] = set()
    for path in SKILL_DIR.glob("*/SKILL.md"):
        words |= set(re.findall(r"\b[A-Z]\w+\b", path.read_text(encoding="utf-8")))
    # Discover declarations from source independently of the generated catalog.
    declared: set[str] = set()
    task_dirs = (ROOT / "src/qdash/workflow/calibtasks", *bundled_task_directories().values())
    for path in (path for task_dir in task_dirs for path in task_dir.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                value = None
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    if item.target.id == "name":
                        value = item.value
                elif isinstance(item, ast.Assign):
                    if any(isinstance(t, ast.Name) and t.id == "name" for t in item.targets):
                        value = item.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    declared.add(value.value)
    return names | (words & declared)


def test_tasks_used_by_templates_and_skills_are_documented() -> None:
    catalog = _packaged_catalog()
    used = _used_task_names()
    assert used <= catalog.keys(), f"Tasks missing from catalog: {sorted(used - catalog.keys())}"
    # Guard the inventory itself so a parsing change cannot silently shrink it.
    assert {
        "ConfigureAll",
        "CorrectCaptureDelay",
        "CheckResonatorSpectroscopy",
        "CreateDRAGHPIPulse",
        "CheckGEFRelaxation",
        "CheckCrossResonance",
        "ZX90InterleavedRandomizedBenchmarking",
        "QubexEmulatorBringUp",
    } <= used
    undocumented = sorted(name for name in used if not catalog[name].get("documentation"))
    assert undocumented == []
    for name in used:
        documentation = TaskDocumentation.model_validate(catalog[name]["documentation"])
        assert documentation.when_to_use, name
        assert catalog[name]["description"] == documentation.description


def test_template_inventory_is_independent_of_catalog_and_quote_style() -> None:
    source = """
TaskCall(name = 'MissingFromCatalog')
workflow.TaskCall(
    name="AnotherMissingTask", run={"shots": 100}
)
OtherObject(name="NotATask")
"""
    assert _template_task_names(source) == {"MissingFromCatalog", "AnotherMissingTask"}


def test_missing_catalog_task_fails_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _packaged_catalog()
    del catalog["CheckRabi"]
    monkeypatch.setattr(__import__(__name__, fromlist=["_"]), "_packaged_catalog", lambda: catalog)
    with pytest.raises(AssertionError, match=r"Tasks missing from catalog.*CheckRabi"):
        test_tasks_used_by_templates_and_skills_are_documented()
