"""The starter plugin in `examples/minimal-backend-plugin/` passes the SDK conformance kit, and
the kit accepts the plugins this repository ships.

The example is a copy-paste template outside the uv workspace, so these tests put its `src/` on
`sys.path` instead of installing it, and undo the task registrations its import makes.
"""

from __future__ import annotations

import importlib
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from qdash.api.lib.task_catalog import (
    PluginTaskCatalog,
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.common.config.topology import TopologyDefinition
from qdash.datamodel.task_knowledge_markdown import read_markdown_tree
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
ENTRY_POINT = "qdash_minimal_backend.plugin:PLUGIN"
FORBIDDEN = ("numpy", "qdash_minimal_backend.backend", "qdash_minimal_backend.tasks")
CHIP: dict[str, Any] = {"chip_id": "lab-chip"}


@pytest.fixture
def example(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.syspath_prepend(str(EXAMPLE_SRC))
    with isolated_task_registry("qdash_minimal_backend"):
        yield


def example_attr(module: str, attribute: str) -> Any:
    return getattr(importlib.import_module(f"qdash_minimal_backend.{module}"), attribute)


class StoredCalibration:
    def __init__(self, data: dict[str, dict[str, dict[str, object]]]) -> None:
        self.data = data

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})


@pytest.mark.usefixtures("example")
def test_example_plugin_passes_the_conformance_kit() -> None:
    backend_cls = example_attr("backend", "MinimalLabBackend")

    report = run_plugin_conformance(
        example_attr("plugin", "PLUGIN"),
        entry_point=ENTRY_POINT,
        backend_factories={"minimal_lab": lambda: backend_cls({**CHIP, "backend_options": {}})},
        extra_forbidden_prefixes=FORBIDDEN,
        check_references=True,
    )

    assert report == ConformanceReport(
        plugin_id="minimal-lab",
        entry_point_checked=True,
        manifests=("minimal_lab",),
        backends=("minimal_lab",),
        tasks=(("minimal_lab", "CheckRabi"), ("minimal_lab", "CheckResonator")),
        knowledge=("minimal-lab-tasks",),
        catalog_tasks=(("minimal_lab", "CheckResonator"), ("minimal_lab", "CheckRabi")),
    )


@pytest.mark.usefixtures("example")
def test_example_tasks_calibrate_a_qubit_from_its_stored_readout_frequency() -> None:
    backend = example_attr("backend", "MinimalLabBackend")(CHIP)
    backend.connect()
    importlib.import_module("qdash_minimal_backend.tasks")
    resonator = assert_task_conforms(
        example_attr("tasks", "check_resonator"), backend=backend, qid="2"
    )
    assert resonator is not None
    readout = resonator.output_parameters["readout_frequency"].value
    assert readout == pytest.approx(10.04, abs=1e-3)
    [figure] = resonator.figures
    assert isinstance(figure, FigureArtifact)
    assert figure.plotly_json is not None
    assert figure.plotly_json["layout"]["title"]["text"] == "Q2 resonator"

    rabi_cls = example_attr("tasks", "CheckRabi")
    with pytest.raises(AssertionError, match="No Rabi oscillation"):
        assert_task_conforms(rabi_cls, backend=backend, qid="2")
    backend.bind_calibration_data_provider(
        StoredCalibration({"2": {"readout_frequency": {"value": readout, "unit": "GHz"}}})
    )
    rabi = assert_task_conforms(rabi_cls, backend=backend, qid="2")
    assert rabi is not None
    assert rabi.output_parameters["pi_amplitude"].value == pytest.approx(0.22, abs=0.01)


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
    assert set(tasks) == {"CheckResonator", "CheckRabi"}
    assert tasks["CheckResonator"].description == (
        "Sweeps the readout frequency and stores the reflection dip."
    )
    assert tasks["CheckResonator"].output_parameters == ["readout_frequency"]
    assert tasks["CheckResonator"].run_parameters["points"]["value"] == 401
    readout = tasks["CheckRabi"].input_parameters["readout_frequency"]
    assert readout["resolution"] == "database_or_default"
    assert readout["unit"] == "GHz"
    assert tasks["CheckRabi"].output_parameters == ["pi_amplitude"]


@pytest.mark.usefixtures("example")
def test_example_topologies_validate_as_qdash_topologies() -> None:
    directory = example_attr("plugin", "topologies_dir")()
    paths = sorted(directory.glob("*.yaml"))

    assert [path.stem for path in paths] == ["minimal-2q"]
    for path in paths:
        topology = TopologyDefinition(**yaml.safe_load(path.read_text(encoding="utf-8")))
        assert topology.id == path.stem
        assert topology.muxes == {0: [0, 1]}


def test_example_knowledge_reads_without_warnings() -> None:
    found, warnings = read_markdown_tree(EXAMPLE_SRC / "qdash_minimal_backend" / "knowledge")

    assert warnings == []
    assert [(task_dir.name, entry["category"]) for task_dir, entry in found] == [
        ("CheckRabi", "one_qubit")
    ]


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
    with isolated_task_registry("qdash_minimal_backend.tasks"):
        importlib.import_module("qdash_minimal_backend.tasks")
        raise RuntimeError("boom")


@pytest.mark.usefixtures("example")
def test_example_tasks_register_again_in_each_isolated_block() -> None:
    package = importlib.import_module("qdash_minimal_backend")
    seen = []
    for fail in (False, True, False):
        if fail:
            with pytest.raises(RuntimeError, match="boom"):
                import_example_tasks_then_fail()
        else:
            with isolated_task_registry("qdash_minimal_backend.tasks"):
                from qdash_minimal_backend import tasks  # ty: ignore[import-not-found]

                registered = BaseTask.registry["minimal_lab"]
                assert registered["CheckRabi"] is tasks.CheckRabi
                assert registered["CheckResonator"] is tasks.check_resonator
                seen.append(tasks)
        assert not hasattr(package, "tasks")
        assert "minimal_lab" not in BaseTask.registry

    assert seen[0] is not seen[1]
