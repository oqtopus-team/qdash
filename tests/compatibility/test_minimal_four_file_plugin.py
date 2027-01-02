"""The smallest backend plugin runs end to end: four files, importing only ``qdash.plugin_sdk``.

``plugins/sdk_v1_5/four_file/`` holds a whole plugin distribution: ``pyproject.toml``, and
``plugin.py``, ``backend.py`` and ``tasks.py`` in an ``__init__``-free package. These tests
install it as its entry point names it, check it with the conformance kit, and run its task
on two qubits the way a calibration run does: lowered by ``qdash.workflow.planning``,
admitted by the core scheduler, and run and recorded by ``qdash.workflow.execution``.
"""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import BaseBackend, PluginSpec
from qdash.plugin_sdk.testing import (
    assert_backend_conforms,
    assert_valid_plugin_spec,
    isolated_task_registry,
    run_plugin_conformance,
)
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.inmemory.task_result_history import InMemoryTaskResultHistoryRepository
from qdash.workflow.backends.registry import build_backend
from qdash.workflow.calibtasks.loader import backend_tasks
from qdash.workflow.execution.record import ExecutionRecord
from qdash.workflow.execution.session import ExecutionSession
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.planning import CalibrationSegment, PlanningContext, lower_calibration_spec

if TYPE_CHECKING:
    from collections.abc import Iterator

    from qdash.plugin_sdk import BaseTask
    from tests.compatibility.conftest import FrozenEnv

DISTRIBUTION = Path(__file__).resolve().parent / "plugins" / "sdk_v1_5" / "four_file"
PACKAGE = "four_file_lab"
BACKEND = "four_file_lab"
CHIP, PROJECT, USER = "four-file-chip", "project", "alice"
QIDS = ("0", "1")
FREQUENCIES = {"0": 5.0, "1": 5.2}


def _entry_point() -> tuple[str, str]:
    project = tomllib.loads((DISTRIBUTION / "pyproject.toml").read_text(encoding="utf-8"))
    [(name, value)] = project["project"]["entry-points"]["qdash.plugins"].items()
    assert isinstance(name, str)
    assert isinstance(value, str)
    return name, value


def load_plugin() -> PluginSpec:
    """The spec the distribution's entry point names, imported as QDash imports it."""
    _, value = _entry_point()
    module_name, _, attribute = value.partition(":")
    plugin = getattr(importlib.import_module(module_name), attribute)
    assert isinstance(plugin, PluginSpec)
    return plugin


@pytest.fixture
def four_file(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The distribution on ``sys.path``, as installing it would put it, forgotten afterwards."""
    monkeypatch.syspath_prepend(str(DISTRIBUTION))
    with isolated_task_registry(PACKAGE):
        yield


@pytest.fixture
def installed(four_file: None, frozen_env: FrozenEnv) -> FrozenEnv:
    """QDash with only the four-file plugin installed, through the entry point it declares."""
    frozen_env.install(dict([_entry_point()]))
    return frozen_env


def test_the_distribution_is_four_files_that_import_only_the_plugin_sdk() -> None:
    files = sorted(
        path.relative_to(DISTRIBUTION).as_posix()
        for path in DISTRIBUTION.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )
    assert files == [
        "four_file_lab/backend.py",
        "four_file_lab/plugin.py",
        "four_file_lab/tasks.py",
        "pyproject.toml",
    ]
    project = tomllib.loads((DISTRIBUTION / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["dependencies"] == ["qdash-plugin-sdk", "typing-extensions>=4.6.0"]
    assert _entry_point() == ("four-file-lab", "four_file_lab.plugin:PLUGIN")
    for path in sorted((DISTRIBUTION / PACKAGE).glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
                modules = [node.module]
            else:
                continue
            for module in modules:
                root = module.partition(".")[0]
                allowed = module.startswith("qdash.plugin_sdk") or root in {
                    "typing_extensions",
                    *sys.stdlib_module_names,
                }
                assert allowed, f"{path.name} imports {module}"


@pytest.mark.usefixtures("four_file")
def test_the_plugin_passes_the_conformance_kit() -> None:
    name, value = _entry_point()
    plugin = load_plugin()

    assert plugin.id == name
    assert_valid_plugin_spec(plugin, check_references=True)
    report = run_plugin_conformance(
        plugin,
        entry_point=value,
        # Loading the spec must not import the adapter or the tasks.
        extra_forbidden_prefixes=(f"{PACKAGE}.backend", f"{PACKAGE}.tasks"),
        backend_factories={BACKEND: build_four_file_backend},
        check_notes=False,
    )
    assert report.backends == (BACKEND,)
    assert report.tasks == ((BACKEND, "CheckFourFileT1"),)


class StoredFrequencies:
    """The stored calibration a run reads its inputs from: each qubit's frequency."""

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        if qid not in FREQUENCIES:
            return {}
        return {"qubit_frequency": {"value": FREQUENCIES[qid], "unit": "GHz"}}

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return {}


def build_four_file_backend() -> BaseBackend:
    """The backend, built from its adapter reference as QDash's worker builds it, with the
    stored calibration QDash binds before an execution."""
    [backend_spec] = load_plugin().backends
    module_name, _, attribute = backend_spec.adapter.partition(":")
    backend = getattr(importlib.import_module(module_name), attribute)({"chip_id": CHIP})
    assert isinstance(backend, BaseBackend)
    backend.bind_calibration_data_provider(StoredFrequencies())
    return backend


class History(InMemoryTaskResultHistoryRepository):
    """The in-memory task history, with the source lookup the session never uses."""

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not used by these runs."""


def test_qdash_builds_the_backend_and_loads_the_task(installed: FrozenEnv) -> None:
    backend = build_backend(BACKEND, {"chip_id": CHIP})

    assert type(backend).__module__ == f"{PACKAGE}.backend"
    assert_backend_conforms(backend, expected_name=BACKEND, check_notes=False)
    assert sorted(backend_tasks(BACKEND)) == ["CheckFourFileT1"]


def test_a_one_qubit_step_runs_through_planning_and_execution(
    installed: FrozenEnv, tmp_path: Path
) -> None:
    backend = build_backend(BACKEND, {"chip_id": CHIP})
    registry: dict[str, type[BaseTask]] = dict(backend_tasks(BACKEND))
    qid_to_mux = {qid: int(qid) for qid in QIDS}
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": list(QIDS)},
            "steps": [
                {"type": "OneQubit", "step_id": "t1", "tasks": [{"name": "CheckFourFileT1"}]}
            ],
        }
    )
    segments = lower_calibration_spec(
        spec,
        step_targets={},
        task_registry=registry,
        backend=backend,
        planning=PlanningContext(
            chip_id=CHIP,
            candidate_qids=frozenset(QIDS),
            qid_to_mux=qid_to_mux,
            calibration_state={},
            backend=type(backend),
        ),
    )
    [segment] = [s for s in segments if isinstance(s, CalibrationSegment)]
    store = InMemoryCalibrationStateStore()
    for qid, frequency in FREQUENCIES.items():
        store.seed(
            CalibrationTarget(PROJECT, CHIP, qid, "qubit"),
            {"qubit_frequency": {"value": frequency, "unit": "GHz"}},
        )
    history = History()
    session = ExecutionSession(
        backend,
        state_store=store,
        history=TaskHistoryRecorder(history, InMemoryChipHistoryRepository(), None),
        username=USER,
        chip_id=CHIP,
        calib_dir=str(tmp_path),
        task_registry=registry,
        qid_to_mux=qid_to_mux,
    )
    record = ExecutionRecord.create(
        username=USER,
        execution_id="20261231-004",
        calib_data_path=str(tmp_path),
        chip_id=CHIP,
        project_id=PROJECT,
        repository=InMemoryExecutionRepository(),
    )
    record.save()
    backend.connect()
    try:
        summary = session.run(segment.plan, execution_record=record)
    finally:
        backend.disconnect()

    assert summary.status_counts == {"succeeded": len(QIDS)}, summary.errors
    # A backend without a BatchCapability runs one target per call.
    assert summary.batches_executed == len(QIDS)
    for qid, frequency in FREQUENCIES.items():
        stored = store.read_parameters(CalibrationTarget(PROJECT, CHIP, qid, "qubit")) or {}
        assert stored["t1"]["value"] == pytest.approx(10.0 * frequency + int(qid))
        assert stored["t1"]["unit"] == "μs"
