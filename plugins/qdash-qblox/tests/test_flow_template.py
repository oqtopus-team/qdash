"""Targets, scheduling mode, and tasks of the Qblox calibration and smoke-test templates."""

from __future__ import annotations

import ast
import importlib
import json
from dataclasses import dataclass
from typing import Any

import pytest
from qdash.calibration import MuxTargets, OneQubit, QubitTargets, TaskCall

from qdash.api.services.flow.target_defaults import resolve_target_defaults
from qdash.datamodel.flow_targets import FlowTargetOverride
from qdash.workflow.service.calibration_flow import SESSION_NAME_ATTRIBUTE
from qdash_qblox.manifest import FLOW_TEMPLATES_DIR

calibration = importlib.import_module("qdash_qblox.templates.qblox_calibration")
smoke = importlib.import_module("qdash_qblox.templates.qblox_hardware_smoke_test")
# Outside a Prefect run the flow body is ``.fn``; the root tests/conftest.py replaces Prefect's
# decorator with a pass-through, so the template function is then the body itself.
run_calibration = getattr(calibration.qblox_calibration, "fn", calibration.qblox_calibration)
run_smoke_test = getattr(smoke.qblox_hardware_smoke_test, "fn", smoke.qblox_hardware_smoke_test)
DEFAULT_TASKS = [
    "CheckResonatorSpectroscopy",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckT1",
    "CheckRamsey",
]


@dataclass(frozen=True)
class FakeContext:
    username: str
    chip_id: str
    project_id: str | None
    backend: str | None


class FakeSession:
    def __init__(self, context: FakeContext) -> None:
        self.context = context

    @classmethod
    def from_context(cls, context: FakeContext) -> FakeSession:
        return cls(context)

    def run(
        self, targets: Any, steps: list[Any], *, tags: list[str] | None = None
    ) -> dict[str, Any]:
        return {"context": self.context, "targets": targets, "steps": steps, "tags": tags}


def fake_resolve(username, chip_id, *, project_id=None, backend=None) -> FakeContext:
    return FakeContext(username, chip_id, project_id, backend)


@pytest.fixture(autouse=True)
def fake_session(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (calibration, smoke):
        monkeypatch.setattr(module, "CalibrationSession", FakeSession)
        monkeypatch.setattr(module, "resolve_calib_context", fake_resolve)


def test_entrypoints_are_calibration_flows_with_their_session_names() -> None:
    assert getattr(calibration.qblox_calibration, SESSION_NAME_ATTRIBUTE) == "Qblox Calibration"
    assert (
        getattr(smoke.qblox_hardware_smoke_test, SESSION_NAME_ATTRIBUTE)
        == "Qblox Hardware Smoke Test"
    )


def test_calibration_defaults_to_qubits_0_and_1_one_at_a_time() -> None:
    result = run_calibration(username="alice", project_id="p")

    assert result["context"] == FakeContext("alice", "QBLOX-2Q", "p", "qblox")
    assert result["targets"] == QubitTargets(qids=["0", "1"])
    [step] = result["steps"]
    assert isinstance(step, OneQubit)
    assert step.execution_mode == "sequential"
    assert [call.name for call in step.tasks] == DEFAULT_TASKS


def test_mux_ids_take_precedence_and_tasks_narrow_the_run() -> None:
    result = run_calibration(
        username="alice", mux_ids=[1], qids=["0"], tasks=[TaskCall(name="CheckT1")]
    )
    assert result["targets"] == MuxTargets(mux_ids=[1], exclude_qids=[])
    assert [call.name for call in result["steps"][0].tasks] == ["CheckT1"]


def test_the_smoke_test_runs_three_tasks_on_qubit_0_and_tags_itself() -> None:
    result = run_smoke_test(username="alice", tags=["lab"])
    assert result["targets"] == QubitTargets(qids=["0"])
    assert [call.name for call in result["steps"][0].tasks] == DEFAULT_TASKS[:3]
    assert result["tags"] == ["lab", "smoke-test"]


@pytest.mark.parametrize(
    ("filename", "function", "expected"),
    [
        ("qblox_calibration.py", "qblox_calibration", ["0", "1"]),
        ("qblox_hardware_smoke_test.py", "qblox_hardware_smoke_test", ["0"]),
    ],
)
def test_execution_dialog_reads_the_default_targets(filename, function, expected) -> None:
    source = (FLOW_TEMPLATES_DIR / filename).read_text(encoding="utf-8")
    assert resolve_target_defaults(source, function, {}) == FlowTargetOverride(qids=expected)


def test_the_template_index_marks_both_templates_experimental() -> None:
    entries = json.loads((FLOW_TEMPLATES_DIR / "templates.json").read_text(encoding="utf-8"))
    assert [entry["id"] for entry in entries] == ["qblox_calibration", "qblox_hardware_smoke_test"]
    for entry in entries:
        assert entry["category"] == "experimental"
        assert entry["backend"] == "qblox"
        assert entry["name"].endswith("(Experimental)")
        assert entry["description"].startswith("Experimental:")
        assert (FLOW_TEMPLATES_DIR / entry["filename"]).is_file()


def test_the_templates_say_dummy_schedules_run_only_with_a_dummy_cluster() -> None:
    """A replay-only deployment (``dummy_cluster: false``) must not read as executing schedules."""
    entries = json.loads((FLOW_TEMPLATES_DIR / "templates.json").read_text(encoding="utf-8"))
    for entry in entries:
        assert "dummy_cluster set to true" in entry["description"]
        docstring = ast.get_docstring(
            ast.parse((FLOW_TEMPLATES_DIR / entry["filename"]).read_text(encoding="utf-8"))
        )
        assert docstring is not None
        assert "``dummy_cluster: true``" in docstring
        assert "``dummy_cluster: false``" in docstring
    calibration = next(entry for entry in entries if entry["id"] == "qblox_calibration")
    assert "the schedules run on dummy Clusters and" not in calibration["description"]


def test_the_default_targets_are_not_shared_between_runs() -> None:
    first = run_calibration(username="alice")
    first["targets"].qids.append("7")

    assert calibration.QIDS == ["0", "1"]
