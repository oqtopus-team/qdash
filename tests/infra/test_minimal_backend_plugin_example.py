"""The starter plugin in `examples/minimal-backend-plugin/` works with QDash itself, and the
conformance kit accepts the plugins this repository ships.

The example is the unedited output of `scripts/scaffold_plugin.py --name minimal-lab`;
`tests/infra/test_scaffold_plugin.py` keeps it identical to the scaffold and runs the
example's own suite, Ruff, and ty. These tests cover what that suite cannot: the QDash API's
declared task catalog and the task registry isolation the kit relies on. The example sits
outside the uv workspace, so they put its `src/` on `sys.path` instead of installing it, and
undo the task registrations its import makes.
"""

from __future__ import annotations

import importlib
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.lib.task_catalog import (
    PluginTaskCatalog,
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.plugin_sdk import BaseTask, FigureArtifact
from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_plugin_entry_point_isolation,
    assert_task_conforms,
    assert_valid_plugin_spec,
    isolated_task_registry,
    run_plugin_conformance,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_SRC = REPO_ROOT / "examples/minimal-backend-plugin/src"
QIBOCAL_SRC = REPO_ROOT / "plugins/qdash-qibocal-emulator/src"
PACKAGE = "qdash_minimal_lab"
ENTRY_POINT = f"{PACKAGE}.plugin:PLUGIN"
FORBIDDEN = ("numpy", f"{PACKAGE}.backend", f"{PACKAGE}.tasks")
CHIP: dict[str, Any] = {"chip_id": "lab-chip"}


@pytest.fixture
def example(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.syspath_prepend(str(EXAMPLE_SRC))
    with isolated_task_registry(PACKAGE):
        yield


def example_attr(module: str, attribute: str) -> Any:
    return getattr(importlib.import_module(f"{PACKAGE}.{module}"), attribute)


@pytest.mark.usefixtures("example")
def test_example_plugin_passes_the_conformance_kit() -> None:
    backend_cls = example_attr("backend", "MinimalLabBackend")

    report = run_plugin_conformance(
        example_attr("plugin", "PLUGIN"),
        entry_point=ENTRY_POINT,
        backend_factories={"minimal_lab": lambda: backend_cls({**CHIP, "backend_options": {}})},
        extra_forbidden_prefixes=FORBIDDEN,
        check_references=True,
        require_raw_data=True,
    )

    assert report == ConformanceReport(
        plugin_id="minimal-lab",
        entry_point_checked=True,
        manifests=("minimal_lab",),
        backends=("minimal_lab",),
        tasks=(("minimal_lab", "CheckT1"),),
        knowledge=(),
        catalog_tasks=(("minimal_lab", "CheckT1"),),
    )


@pytest.mark.usefixtures("example")
def test_example_check_t1_measures_the_mock_qubit() -> None:
    backend = example_attr("backend", "MinimalLabBackend")(CHIP)
    backend.connect()
    importlib.import_module(f"{PACKAGE}.tasks")

    result = assert_task_conforms(
        example_attr("tasks.one_qubit_coarse", "CheckT1"),
        backend=backend,
        qid="2",
        require_raw_data=True,
    )

    assert result is not None
    # The mock controller's qubit 2 relaxes with T1 = 50 μs.
    assert result.output_parameters["t1"].value == pytest.approx(50.0, abs=1.5)
    assert result.output_parameters["t1"].unit == "μs"
    [figure] = result.figures
    assert isinstance(figure, FigureArtifact)
    assert figure.plotly_json is not None
    assert figure.plotly_json["layout"]["title"]["text"] == "Q2 T1"


@pytest.fixture
def declared_catalogs() -> Iterator[None]:
    clear_declared_catalog_cache()
    yield
    clear_declared_catalog_cache()


@pytest.mark.usefixtures("example", "declared_catalogs")
def test_task_catalog_lists_the_example_tasks_from_the_declared_catalog() -> None:
    [backend] = example_attr("plugin", "PLUGIN").backends
    assert backend.task_catalog is not None
    catalog = PluginTaskCatalog("minimal_lab", backend.task_catalog, "qdash.plugins task catalog")

    listed = declared_catalog_tasks(catalog)

    assert listed is not None
    tasks = {task.name: task for task in listed}
    assert set(tasks) == {"CheckT1"}
    assert tasks["CheckT1"].description == (
        "Sweeps the delay after a pi pulse and fits the exponential decay."
    )
    assert tasks["CheckT1"].output_parameters == ["t1"]
    assert tasks["CheckT1"].run_parameters["shots"]["value"] == 1024
    frequency = tasks["CheckT1"].input_parameters["qubit_frequency"]
    assert frequency["resolution"] == "database_or_default"
    assert frequency["unit"] == "GHz"


@pytest.mark.parametrize(
    "entry_point",
    sorted(ep.value for ep in entry_points(group="qdash.plugins")),
)
def test_kit_accepts_the_installed_workspace_plugins(entry_point: str) -> None:
    assert_plugin_entry_point_isolation(entry_point)


def test_kit_accepts_the_qibocal_emulator_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(QIBOCAL_SRC))
    with isolated_task_registry("qdash_qibocal_emulator"):
        module = assert_plugin_entry_point_isolation(
            "qdash_qibocal_emulator.plugin:PLUGIN",
            extra_forbidden_prefixes=("numpy", "qibo", "qibocal", "qibolab"),
        )
        assert_valid_plugin_spec(module.PLUGIN)


def import_example_tasks_then_fail() -> None:
    with isolated_task_registry(f"{PACKAGE}.tasks"):
        importlib.import_module(f"{PACKAGE}.tasks")
        raise RuntimeError("boom")


@pytest.mark.usefixtures("example")
def test_example_tasks_register_again_in_each_isolated_block() -> None:
    package = importlib.import_module(PACKAGE)
    seen = []
    for fail in (False, True, False):
        if fail:
            with pytest.raises(RuntimeError, match="boom"):
                import_example_tasks_then_fail()
        else:
            with isolated_task_registry(f"{PACKAGE}.tasks"):
                tasks = importlib.import_module(f"{PACKAGE}.tasks.one_qubit_coarse")

                registered = BaseTask.registry["minimal_lab"]
                assert registered["CheckT1"] is tasks.CheckT1
                seen.append(tasks)
        assert not hasattr(package, "tasks")
        assert "minimal_lab" not in BaseTask.registry

    assert seen[0] is not seen[1]
