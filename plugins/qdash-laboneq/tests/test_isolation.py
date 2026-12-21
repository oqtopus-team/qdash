"""API-layer isolation: what each plugin module imports, from QDash and from LabOne Q."""

from __future__ import annotations

import ast
from pathlib import Path

from isolation import imported_modules

SRC = Path(__file__).resolve().parents[1] / "src" / "qdash_laboneq"
LABONEQ_MODULES = {"laboneq", "laboneq_applications", "zhinst"}
# Flow templates are user flow source the worker runs as a QDash flow, so they import the
# public flow authoring API; nothing in the plugin package imports them.
TEMPLATES_DIR = SRC / "templates"
TEMPLATE_QDASH_PACKAGES = ("qdash.calibration", "qdash.workflow")
# Only these import LabOne Q, and only inside a function that runs when the worker connects,
# builds an experiment, or verifies an export.
LABONEQ_IMPORTERS = {"backend/runtime.py", "backend/export.py"}


def _imports(path: Path) -> list[tuple[ast.AST, str]]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[tuple[ast.AST, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            found.append((node, node.module))
    return found


def _within(module: str, packages: tuple[str, ...]) -> bool:
    return any(module == package or module.startswith(f"{package}.") for package in packages)


def test_importing_every_module_never_imports_laboneq() -> None:
    modules = sorted(
        ".".join(path.relative_to(SRC.parent).with_suffix("").parts)
        for path in SRC.rglob("*.py")
        if not path.is_relative_to(TEMPLATES_DIR) and path.name != "__init__.py"
    )
    loaded = imported_modules("\n".join(f"import {module}" for module in modules))
    assert "qdash_laboneq" in loaded
    assert not loaded & LABONEQ_MODULES


def test_the_api_side_imports_neither_the_backend_nor_numpy() -> None:
    loaded = imported_modules("import qdash_laboneq.plugin\nimport qdash_laboneq.manifest")
    assert not loaded & {"numpy", "yaml", *LABONEQ_MODULES}


def test_plugin_modules_import_only_the_plugin_sdk_from_qdash() -> None:
    for path in SRC.rglob("*.py"):
        if path.is_relative_to(TEMPLATES_DIR):
            continue
        for _, name in _imports(path):
            if _within(name, ("qdash",)):
                assert _within(name, ("qdash.plugin_sdk",)), f"{path}: imports {name}"


def test_flow_templates_import_only_the_flow_authoring_api() -> None:
    templates = sorted(TEMPLATES_DIR.glob("*.py"))
    assert templates
    for path in templates:
        for _, name in _imports(path):
            if _within(name, ("qdash",)):
                assert _within(name, TEMPLATE_QDASH_PACKAGES), f"{path.name}: imports {name}"
            assert not _within(name, ("qdash_laboneq",)), f"{path.name}: imports {name}"


def test_no_plugin_module_imports_the_flow_templates() -> None:
    for path in SRC.rglob("*.py"):
        for _, name in _imports(path):
            assert not _within(name, ("qdash_laboneq.templates",)), f"{path} imports {name}"


def test_only_the_runtime_and_the_exporter_import_laboneq_and_only_lazily() -> None:
    importers = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        for _, name in _imports(path)
        if name.split(".")[0] in LABONEQ_MODULES
    }
    assert importers == LABONEQ_IMPORTERS
    for relative in LABONEQ_IMPORTERS:
        for node in ast.parse((SRC / relative).read_text()).body:
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not any(n.split(".")[0] in LABONEQ_MODULES for n in names), relative


def test_tasks_never_reach_the_runtime_or_replay_data() -> None:
    # A task asks the backend for an acquisition; it never picks the data source itself.
    for path in (SRC / "tasks").rglob("*.py"):
        for _, name in _imports(path):
            assert not _within(
                name, ("qdash_laboneq.backend.runtime", "qdash_laboneq.backend.replay")
            ), f"{path} imports {name}"
