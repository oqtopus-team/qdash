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

from qdash.api.lib.task_catalog import (
    ConstantCollector,
    PluginTaskSource,
    default_import_roots,
    discover_tasks,
)
from qdash.api.lib.task_catalog.plugins import resolve_module_source
from qdash.plugin_sdk import BaseTask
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
        backend_factories={"minimal_lab": lambda: backend_cls({"backend_options": {}})},
        extra_forbidden_prefixes=("numpy", "qdash_minimal_backend.backend"),
        check_references=True,
    )

    assert report == ConformanceReport(
        plugin_id="minimal-lab",
        entry_point_checked=True,
        manifests=(),
        backends=("minimal_lab",),
        tasks=(("minimal_lab", "CheckRabi"), ("minimal_lab", "CheckResonator")),
    )


@pytest.mark.usefixtures("example")
def test_example_tasks_calibrate_a_qubit_from_its_stored_readout_frequency() -> None:
    backend = example_attr("backend", "MinimalLabBackend")({})
    backend.connect()
    importlib.import_module("qdash_minimal_backend.tasks")
    resonator = assert_task_conforms(
        example_attr("tasks", "CheckResonator"), backend=backend, qid="2"
    )
    assert resonator is not None
    readout = resonator.output_parameters["readout_frequency"].value
    assert readout == pytest.approx(10.04, abs=1e-3)

    rabi_cls = example_attr("tasks", "CheckRabi")
    with pytest.raises(AssertionError, match="No Rabi oscillation"):
        assert_task_conforms(rabi_cls, backend=backend, qid="2")
    backend.bind_calibration_data_provider(
        StoredCalibration({"2": {"readout_frequency": {"value": readout, "unit": "GHz"}}})
    )
    rabi = assert_task_conforms(rabi_cls, backend=backend, qid="2")
    assert rabi is not None
    assert rabi.output_parameters["pi_amplitude"].value == pytest.approx(0.22, abs=0.01)


@pytest.mark.usefixtures("example")
def test_task_catalog_lists_the_example_tasks_from_source() -> None:
    [(directory, module_file)] = resolve_module_source("qdash_minimal_backend.tasks")
    assert module_file == "tasks.py"
    source = PluginTaskSource(
        backend="minimal_lab",
        module="qdash_minimal_backend.tasks",
        source="qdash.plugins task module",
        directory=directory,
        module_file=module_file,
    )
    collector = ConstantCollector(import_roots=(EXAMPLE_SRC, *default_import_roots()))

    discovery = discover_tasks(directory, directory, collector, source.include)

    assert discovery.documentation_errors == []
    tasks = {task.name: task for task in discovery.tasks}
    assert set(tasks) == {"CheckResonator", "CheckRabi"}
    assert tasks["CheckResonator"].output_parameters == ["readout_frequency"]
    assert tasks["CheckResonator"].run_parameters["points"]["value"] == 401
    readout = tasks["CheckRabi"].input_parameters["readout_frequency"]
    assert readout["resolution"] == "database_or_default"
    assert readout["unit"] == "GHz"
    assert tasks["CheckRabi"].output_parameters == ["pi_amplitude"]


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
                assert registered["CheckResonator"] is tasks.CheckResonator
                seen.append(tasks)
        assert not hasattr(package, "tasks")
        assert "minimal_lab" not in BaseTask.registry

    assert seen[0] is not seen[1]
