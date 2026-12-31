"""A saved Python flow with manual rounds: preview, execute and run on the emulator chip.

The flow is saved through the API, previewed through ``GET /flows/{name}/execution-plan``
and executed through ``POST /flows/{name}/execute`` exactly as the workflow editor does.
The dispatched entrypoint then runs in-process with the recorded parameters and run
context: CalibrationSession, the pipeline preflight, the hardware reservation, the manual
round checks against the emulator chip's wiring and coupling documents, and the steps run
for real on the in-memory MongoDB of ``tests/conftest.py``.

What is stubbed: Prefect dispatch (recorded), deployment registration, and the run's two
tasks: Workflow Core V2 runs stand-ins of CheckRabi and CheckCrossResonance in this process,
which record each target instead of measuring it. The pair planner and the one-qubit
strategies are replaced with failing stubs to prove manual rounds never reach them.
No hardware is involved.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.manual_rounds import ManualRoundsError
from tests.qdash.workflow.test_qubex_emulator_chip_preset import (  # noqa: F401 - pytest fixtures
    CHIP_ID,
    HEADERS,
    USERNAME,
    _create_emulator_chip,
    emulator_deployment,
    project,
)
from tests.qdash.workflow.test_two_qubit_pairs_emulator_e2e import (  # noqa: F401 - fixture
    _run_dispatched_flow,
    coordinator,
)
from tests.qdash.workflow.v2_in_process import record_task_runs

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi.testclient import TestClient

    from tests.qdash.workflow.test_two_qubit_pairs_emulator_e2e import _RecordingCoordinator

FLOW_NAME = "manual_rounds"

SOURCE = """
from prefect import flow

from qdash.calibration import OneQubit, QubitTargets, TaskCall, TwoQubit
from qdash.workflow import CalibrationSession, resolve_calib_context

ONE_QUBIT_ROUNDS = QUBITS


@flow
def manual_rounds(username, chip_id, project_id=None, flow_name=None):
    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    steps = [
        OneQubit(
            step_id="rabi_rounds",
            execution_mode="manual",
            rounds=ONE_QUBIT_ROUNDS,
            tasks=[TaskCall(name="CheckRabi")],
        ),
        TwoQubit(
            step_id="cr_rounds",
            execution_mode="manual",
            rounds=PAIRS,
            tasks=[TaskCall(name="CheckCrossResonance")],
        ),
    ]
    return session.run(QubitTargets(["0", "8", "1", "9", "4", "5"]), steps=steps)
"""
PAIRS = '[[("0", "1"), ("4", "5")], [("8", "9")]]'
QUBITS = '[["0", "8"], ["1", "9"]]'


@pytest.fixture
def workers(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Each ``(task, target)`` the run's stand-in tasks ran, in the order they ran it."""
    from qdash_qubex.tasks.registry import ALL_TASKS

    tasks = [task for task in ALL_TASKS if task.name in ("CheckRabi", "CheckCrossResonance")]
    ran = record_task_runs(monkeypatch, tasks).started

    def forbidden(*_: Any, **__: Any) -> Any:
        raise AssertionError("manual rounds must not be scheduled automatically")

    monkeypatch.setattr("qdash.workflow.service._internal.pair_planning.plan_pairs", forbidden)
    monkeypatch.setattr(
        "qdash.workflow.service._internal.execution.one_qubit_strategy.get_one_qubit_strategy",
        forbidden,
    )
    return ran


def _rounds(ran: list[tuple[str, str]], task: str, sizes: list[int]) -> list[set[str]]:
    """The targets ``task`` ran, cut into consecutive rounds of ``sizes``."""
    targets = [target for name, target in ran if name == task]
    assert len(targets) == sum(sizes), targets
    rounds: list[set[str]] = []
    start = 0
    for size in sizes:
        rounds.append(set(targets[start : start + size]))
        start += size
    return rounds


def _save(client: TestClient, pairs: str = PAIRS, qubits: str = QUBITS) -> dict[str, Any]:
    response = client.post(
        "/flows",
        headers=HEADERS,
        json={
            "name": FLOW_NAME,
            "description": "",
            "code": SOURCE.replace("rounds=PAIRS", f"rounds={pairs}").replace(
                "= QUBITS", f"= {qubits}"
            ),
            "flow_function_name": FLOW_NAME,
            "chip_id": CHIP_ID,
            "tags": [],
            "default_parameters": {"username": USERNAME, "chip_id": CHIP_ID},
        },
    )
    assert response.status_code == 200, response.text
    details = client.get(f"/flows/{FLOW_NAME}", headers=HEADERS)
    assert details.status_code == 200, details.text
    body: dict[str, Any] = details.json()
    return body


def _plan(client: TestClient) -> dict[str, Any]:
    response = client.get(
        f"/flows/{FLOW_NAME}/execution-plan", headers=HEADERS, params={"chip_id": CHIP_ID}
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _execute(
    client: TestClient,
    coordinator: _RecordingCoordinator,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    from qdash.dbmodel.execution.flow import FlowDocument

    response = client.post(f"/flows/{FLOW_NAME}/execute", headers=HEADERS, json={})
    assert response.status_code == 200, response.text
    flow = FlowDocument.find_one({"name": FLOW_NAME}).run()
    assert flow is not None
    return _run_dispatched_flow(
        flow.project_id, flow.flow_function_name, coordinator.runs[-1], monkeypatch
    )


@pytest.fixture
def chip(
    project: None,  # noqa: F811
    emulator_deployment: Path,  # noqa: F811
    test_client: TestClient,
    coordinator: _RecordingCoordinator,  # noqa: F811
) -> None:
    _create_emulator_chip(test_client)


def test_the_saved_flow_previews_and_runs_its_exact_rounds(
    chip: None,
    test_client: TestClient,
    coordinator: _RecordingCoordinator,  # noqa: F811
    workers: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    details = _save(test_client)
    assert details["target_modes"] == []

    plan = _plan(test_client)
    # Every step was read, and the 1Q rounds do not cover the targets.
    assert plan["status"] == "invalid", plan
    assert plan["reason"] is None
    assert plan["has_manual_rounds"] and not plan["target_override_allowed"]
    [run] = plan["runs"]
    assert run["targets"]["qids"] == ["0", "8", "1", "9", "4", "5"]
    one_qubit, two_qubit = run["steps"]
    assert one_qubit["schedule"] == "manual" and one_qubit["tasks"] == ["CheckRabi"]
    assert [r["targets"] for r in one_qubit["rounds"]] == [["0", "8"], ["1", "9"]]
    assert [r["targets"] for r in two_qubit["rounds"]] == [["0-1", "4-5"], ["8-9"]]
    # The 1Q rounds name 4 of the 6 targets: the preview reports what the run rejects.
    assert [issue["message"] for issue in one_qubit["issues"]] == [
        "current qubits 4, 5 are in no round; add them to a round or remove them from the targets"
    ]
    assert two_qubit["issues"] == []

    # The worker rejects the same rounds before any worker starts.
    with pytest.raises(ManualRoundsError, match="current qubits 4, 5 are in no round"):
        _execute(test_client, coordinator, monkeypatch)
    assert workers == []


def test_matching_targets_run_rounds_in_order_without_scheduling(
    chip: None,
    test_client: TestClient,
    coordinator: _RecordingCoordinator,  # noqa: F811
    workers: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _save(test_client, qubits='[["0", "8"], ["1", "9"], ["4"], ["5"]]')
    plan = _plan(test_client)
    assert plan["status"] == "resolved", plan
    assert all(not step["issues"] for step in plan["runs"][0]["steps"])

    result = _execute(test_client, coordinator, monkeypatch)

    # Each round runs after the one before it; the qubits run before the pairs.
    assert _rounds(workers, "CheckRabi", [2, 2, 1, 1]) == [{"0", "8"}, {"1", "9"}, {"4"}, {"5"}]
    assert _rounds(workers, "CheckCrossResonance", [2, 1]) == [{"0-1", "4-5"}, {"8-9"}]
    assert [name for name, _ in workers] == ["CheckRabi"] * 6 + ["CheckCrossResonance"] * 3
    assert sorted(result.steps["cr_rounds"].couplings) == ["0-1", "4-5", "8-9"]
    assert sorted(result.steps["rabi_rounds"].qubits) == ["0", "1", "4", "5", "8", "9"]


def test_invalid_pairs_are_reported_by_the_preview_and_stop_the_run(
    chip: None,
    test_client: TestClient,
    coordinator: _RecordingCoordinator,  # noqa: F811
    workers: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1-2 shares MUX 0 with 0-1; 9-8 is a coupling of the emulator chip only as 8-9.
    _save(test_client, pairs='[[("0", "1"), ("1", "2")], [("9", "8")]]')
    plan = _plan(test_client)
    assert plan["status"] == "invalid"
    messages = [i["message"] for s in plan["runs"][0]["steps"] for i in s["issues"]]
    assert any("share qubit 1" in message for message in messages)

    # The step definition itself is invalid, so the run stops before the pipeline preflight.
    with pytest.raises(ValueError, match=r"steps\[1\].*(?s:.)*share qubit 1"):
        _execute(test_client, coordinator, monkeypatch)
    assert workers == []


def test_target_overrides_are_rejected_by_the_api_and_the_runtime(
    chip: None,
    test_client: TestClient,
    coordinator: _RecordingCoordinator,  # noqa: F811
    workers: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.dbmodel.execution.flow import FlowDocument

    _save(test_client)
    response = test_client.post(
        f"/flows/{FLOW_NAME}/execute",
        headers=HEADERS,
        json={"target_override": {"qids": ["0", "1"]}},
    )
    assert response.status_code == 400
    assert "Target overrides are not accepted" in response.json()["detail"]
    assert coordinator.runs == []

    # A client that bypasses the API still cannot replace the rounds.
    flow = FlowDocument.find_one({"name": FLOW_NAME}).run()
    assert flow is not None
    run = {
        "parameters": {"username": USERNAME, "chip_id": CHIP_ID, "flow_name": FLOW_NAME},
        "context": {"qdash_target_override": {"qids": ["0", "1"]}},
    }
    with pytest.raises(ValueError, match="Target overrides are not accepted"):
        _run_dispatched_flow(flow.project_id, flow.flow_function_name, run, monkeypatch)
    assert workers == []
