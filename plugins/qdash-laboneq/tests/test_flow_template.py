"""Verify the targets, scheduling mode and tasks of the LabOne Q Calibration template."""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass
from typing import Any

import pytest
from helpers import EXAMPLES
from qdash.calibration import MuxTargets, OneQubit, QubitTargets, TaskCall

from qdash.api.services.flow.target_defaults import flow_parameter_names, resolve_target_defaults
from qdash.datamodel.flow_targets import FlowTargetOverride
from qdash.workflow.service._internal.definitions import runtime_target
from qdash.workflow.service._internal.flow_targets import override_target
from qdash.workflow.service.calibration_flow import SESSION_NAME_ATTRIBUTE
from qdash_laboneq.manifest import FLOW_TEMPLATES_DIR

template = importlib.import_module("qdash_laboneq.templates.laboneq_calibration")
SOURCE = (FLOW_TEMPLATES_DIR / "laboneq_calibration.py").read_text(encoding="utf-8")
FUNCTION = "laboneq_calibration"
# The undecorated entrypoint; calling the Prefect flow itself would start a Prefect server. The
# repository's tests/conftest.py stubs @flow as a plain function, which has no .fn.
run_flow = getattr(template.laboneq_calibration, "fn", template.laboneq_calibration)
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
    """Records what the template passes to ``CalibrationSession.run``."""

    def __init__(self, context: FakeContext) -> None:
        self.context = context

    @classmethod
    def from_context(cls, context: FakeContext) -> FakeSession:
        return cls(context)

    def run(
        self, targets: Any, steps: list[Any], *, tags: list[str] | None = None
    ) -> dict[str, Any]:
        return {"context": self.context, "targets": targets, "steps": steps, "tags": tags}


def fake_resolve_calib_context(
    username: str, chip_id: str, *, project_id: str | None = None, backend: str | None = None
) -> FakeContext:
    return FakeContext(username, chip_id, project_id, backend)


@pytest.fixture(autouse=True)
def fake_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(template, "CalibrationSession", FakeSession)
    monkeypatch.setattr(template, "resolve_calib_context", fake_resolve_calib_context)


def test_the_entrypoint_is_a_calibration_flow_with_its_session_name() -> None:
    assert getattr(template.laboneq_calibration, SESSION_NAME_ATTRIBUTE) == "LabOne Q Calibration"


def test_the_backend_choice_is_part_of_the_resolved_context() -> None:
    default = run_flow(username="alice", project_id="p")
    other = run_flow(username="alice", chip_id="lab", backend_name="custom", project_id="p")

    assert default["context"] == FakeContext("alice", "LABONEQ-2Q", "p", "laboneq")
    assert other["context"] == FakeContext("alice", "lab", "p", "custom")


def test_defaults_to_the_example_qpu_s_two_qubits_one_at_a_time() -> None:
    result = run_flow(username="alice")

    # The example QPU defines q0 and q1 only; a default MUX would expand to four qubits.
    assert result["targets"] == QubitTargets(qids=["0", "1"])
    assert template.QIDS == ["0", "1"]
    example = json.loads((EXAMPLES / "emulation" / "qpu.json").read_text(encoding="utf-8"))
    uids = {element["__data__"]["uid"] for element in example["__data__"]["quantum_elements"]}
    assert {f"q{qid}" for qid in template.QIDS} == uids
    # Sequential matches the backend's one-experiment-at-a-time setup lock.
    [step] = result["steps"]
    assert isinstance(step, OneQubit)
    assert step.step_id == "calibration"
    assert step.execution_mode == "sequential"
    assert [call.name for call in step.tasks] == DEFAULT_TASKS
    assert [call.name for call in template.LABONEQ_CALIBRATION_TASKS] == DEFAULT_TASKS


def test_mux_subset_exclusions_and_tasks_narrow_the_run() -> None:
    result = run_flow(
        username="alice",
        mux_ids=[1, 3],
        exclude_qids=["13"],
        tasks=[TaskCall(name="CheckT1")],
        execution_mode="parallel_by_mux",
        tags=["smoke"],
    )

    assert result["targets"] == MuxTargets(mux_ids=[1, 3], exclude_qids=["13"])
    [step] = result["steps"]
    assert [call.name for call in step.tasks] == ["CheckT1"]
    assert step.execution_mode == "parallel_by_mux"
    assert result["tags"] == ["smoke"]


def test_qids_select_qubits_when_no_mux_ids_are_given() -> None:
    result = run_flow(username="alice", qids=["0", "1"])

    assert result["targets"] == QubitTargets(qids=["0", "1"])


def test_mux_ids_take_precedence_over_qids() -> None:
    result = run_flow(username="alice", mux_ids=[3], qids=["0", "1"])

    assert result["targets"] == MuxTargets(mux_ids=[3], exclude_qids=[])


def test_the_default_task_list_is_not_shared_between_runs() -> None:
    first = run_flow(username="alice")
    first["steps"][0].tasks.append(TaskCall(name="CheckT1"))

    second = run_flow(username="alice")

    assert [call.name for call in second["steps"][0].tasks] == DEFAULT_TASKS


def test_execution_dialog_reads_the_template_default_targets() -> None:
    assert resolve_target_defaults(SOURCE, FUNCTION, {}) == FlowTargetOverride(qids=["0", "1"])


@pytest.mark.parametrize(
    "override",
    [
        FlowTargetOverride(mux_ids=[1, 3], exclude_qids=["13"]),
        FlowTargetOverride(qids=["0", "5"]),
    ],
)
def test_template_targets_match_an_execution_override(override: FlowTargetOverride) -> None:
    # FlowService passes the override fields the entrypoint accepts as parameters, and
    # CalibrationSession.run replaces the targets from the run context. Both must agree so the
    # logged and executed targets are the same.
    accepted = flow_parameter_names(SOURCE, FUNCTION)
    parameters = {key: value for key, value in override.model_dump().items() if key in accepted}

    result = run_flow(username="alice", **parameters)

    targets = runtime_target(result["targets"])
    assert targets == override_target(targets, override)


def test_the_template_index_marks_the_template_experimental() -> None:
    [entry] = json.loads((FLOW_TEMPLATES_DIR / "templates.json").read_text(encoding="utf-8"))
    assert entry["category"] == "experimental"
    assert entry["name"] == "LabOne Q Calibration (Experimental)"
    assert entry["description"].startswith("Experimental:")
    assert (entry["backend"], entry["filename"], entry["function_name"]) == (
        "laboneq",
        "laboneq_calibration.py",
        FUNCTION,
    )
