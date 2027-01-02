"""A UI-saved 2Q Automatic Pairs flow runs its directed pairs end to end on the Qubex emulator backend.

The flow is saved and executed through the API exactly as the workflow editor does: the template
source comes from the template catalog, and the saved default parameters hold only the username
and chip ID. The test records the parameters and run context the API hands to Prefect, then runs
the saved flow, materialized by the worker's MongoDB pull step, with exactly those values.
CalibrationSession, the target override, and Workflow Core V2 planning and running the TwoQubit
step on a emulator chip created through the API all run for real, with the in-memory MongoDB of
``tests/conftest.py``.

What is stubbed:

- Prefect: the suite replaces it, so the API's dispatch is recorded instead of creating a flow
  run, ``prefect.context`` exposes the recorded run context, and flow functions run in-process.
- Deployment registration: nothing is registered with Prefect; the stub returns an ID.
- Two-qubit tasks: the Qubex emulator backend has none, so the run's task registry gains
  stand-ins under the template's task names (with the Qubex tasks' run parameters) that record
  each pair they run instead of measuring it, and V2 runs its batches in this process instead of
  in Dask worker processes.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.api.services.flow.execution import DispatchResult
from qdash_qubex.manifest import FLOW_TEMPLATES_DIR
from tests.qdash.workflow.in_process import TaskRuns, record_task_runs
from tests.qdash.workflow.saved_flows import load_saved_flow_module
from tests.qdash.workflow.test_qubex_emulator_chip_preset import (  # noqa: F401 - pytest fixtures
    CHIP_ID,
    HEADERS,
    PROJECT_ID,
    USERNAME,
    _create_emulator_chip,
    emulator_deployment,
    project,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi.testclient import TestClient

    from qdash.api.adapters.prefect.deployment import PrefectDeploymentClient
    from qdash.api.services.flow.execution import ExecutionCoordinator

FLOW_NAME = "pairs_2q"
TEMPLATES_DIR = FLOW_TEMPLATES_DIR
TEMPLATE_ID = "two_qubit_pairs"


class _RecordingDeployment:
    async def register(self, **kwargs: Any) -> str:
        return "deployment-1"

    async def delete(self, *_: Any, **__: Any) -> None:
        return None


class _RecordingCoordinator:
    """Record what the API would send to Prefect instead of creating a flow run."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []

    def ensure_available(self, **_: Any) -> None:
        """No execution holds any hardware here, so every launch passes the preflight."""

    async def dispatch_run(self, **kwargs: Any) -> DispatchResult:
        self.runs.append(kwargs)
        # Each launch is its own flow run, as Prefect creates it: flow-run-1, flow-run-2, ...
        index = len(self.runs)
        return DispatchResult(
            flow_run_id=f"flow-run-{index}",
            flow_run_url=f"http://localhost:4200/runs/flow-run/flow-run-{index}",
            execution_id=f"exec-{index}",
            qdash_ui_url=f"http://localhost:5714/execution/exec-{index}",
        )

    async def delete_deployment(self, *_: Any) -> None:
        return None


@pytest.fixture
def coordinator(tmp_path: Path) -> Iterator[_RecordingCoordinator]:
    from qdash.api.dependencies import get_chip_repository, get_flow_repository, get_flow_service
    from qdash.api.main import app
    from qdash.api.services.flow.service import FlowService
    from qdash.api.services.flow.templates import TemplateCatalog

    recorder = _RecordingCoordinator()
    service = FlowService(
        flow_repository=get_flow_repository(),
        coordinator=cast("ExecutionCoordinator", recorder),
        deployment_client=cast("PrefectDeploymentClient", _RecordingDeployment()),
        chip_repository=get_chip_repository(),
        templates=TemplateCatalog(TEMPLATES_DIR),
    )
    app.dependency_overrides[get_flow_service] = lambda: service
    yield recorder
    app.dependency_overrides.pop(get_flow_service, None)


@pytest.fixture
def task_runs(monkeypatch: pytest.MonkeyPatch) -> TaskRuns:
    """What the run's two-qubit stand-ins ran, each taking a moment, on four workers: what
    may run together does."""
    from qdash_qubex.tasks.registry import ALL_TASKS

    tasks = [t for t in ALL_TASKS if t.task_type == "coupling"]
    return record_task_runs(monkeypatch, tasks, seconds=0.05, max_workers=4)


def _cross_resonance(runs: TaskRuns) -> list[str]:
    """The pairs CheckCrossResonance ran, in the order they started."""
    return [pair for name, pair in runs.started if name == "CheckCrossResonance"]


def _save_template_flow(client: TestClient) -> dict[str, Any]:
    """Save the template as the workflow editor does and return the flow details."""
    template = client.get(f"/flows/templates/{TEMPLATE_ID}", headers=HEADERS)
    assert template.status_code == 200, template.text
    template_body = template.json()
    response = client.post(
        "/flows",
        headers=HEADERS,
        json={
            "name": FLOW_NAME,
            "description": "",
            "code": template_body["code"],
            "flow_function_name": template_body["function_name"],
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


def _run_dispatched_flow(
    project_id: str,
    function_name: str,
    run: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Run the saved flow, pulled as the worker pulls it, with what the API dispatched."""
    context = SimpleNamespace(flow_run=SimpleNamespace(context=run.get("context") or {}))
    monkeypatch.setitem(
        sys.modules,
        "prefect.context",
        SimpleNamespace(FlowRunContext=SimpleNamespace(get=lambda: context)),
    )
    module = load_saved_flow_module(project_id, run["parameters"]["flow_name"])
    return getattr(module, function_name)(**run["parameters"])


def _execute(
    client: TestClient,
    coordinator: _RecordingCoordinator,
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any],
) -> tuple[dict[str, Any], Any]:
    from qdash.dbmodel.execution.flow import FlowDocument

    response = client.post(f"/flows/{FLOW_NAME}/execute", headers=HEADERS, json=body)
    assert response.status_code == 200, response.text
    run = coordinator.runs[-1]
    flow = FlowDocument.find_one({"project_id": PROJECT_ID, "name": FLOW_NAME}).run()
    assert flow is not None
    result = _run_dispatched_flow(PROJECT_ID, flow.flow_function_name, run, monkeypatch)
    return run, result


@pytest.fixture
def saved_flow(
    project: None,  # noqa: F811
    emulator_deployment: Path,  # noqa: F811
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
) -> dict[str, Any]:
    _create_emulator_chip(test_client)
    return _save_template_flow(test_client)


def test_the_saved_template_offers_only_pair_overrides(saved_flow: dict[str, Any]) -> None:
    assert saved_flow["default_parameters"] == {"username": USERNAME, "chip_id": CHIP_ID}
    assert saved_flow["target_modes"] == ["coupling_pairs"]


def test_selected_pairs_run_in_their_direction_on_the_emulator_backend(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
    task_runs: TaskRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = [["0", "1"], ["1", "0"], ["4", "5"]]
    run, result = _execute(
        test_client, coordinator, monkeypatch, {"target_override": {"coupling_pairs": pairs}}
    )

    # The API forwards the selection to the template parameter of the same name
    # and to the run context.
    assert run["parameters"]["coupling_pairs"] == pairs
    assert run["context"]["qdash_target_override"]["coupling_pairs"] == pairs

    # Exactly the selected directed pairs run, 1-0 as well as 0-1, and no other pair.
    assert sorted(_cross_resonance(task_runs)) == ["0-1", "1-0", "4-5"]
    calibration = result.steps["two_qubit_calibration"]
    assert sorted(calibration.successful_couplings()) == ["0-1", "1-0", "4-5"]


def test_selected_pairs_replace_the_saved_pairs(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
    task_runs: TaskRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, _ = _execute(
        test_client,
        coordinator,
        monkeypatch,
        {
            "parameters": {"coupling_pairs": [["4", "5"], ["0", "1"]]},
            "target_override": {"coupling_pairs": [["5", "4"]]},
        },
    )

    assert run["parameters"]["coupling_pairs"] == [["5", "4"]]
    assert _cross_resonance(task_runs) == ["5-4"]


def test_without_an_override_the_saved_pairs_are_grouped_automatically(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
    task_runs: TaskRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = [["0", "1"], ["4", "5"], ["5", "4"]]
    run, result = _execute(
        test_client, coordinator, monkeypatch, {"parameters": {"coupling_pairs": pairs}}
    )

    # No target override; the context carries only the run QDash recorded for the launch.
    assert set(run.get("context") or {}) == {"qdash_calibration_run"}
    # Only the listed pairs run, each in its listed direction.
    assert sorted(_cross_resonance(task_runs)) == ["0-1", "4-5", "5-4"]
    calibration = result.steps["two_qubit_calibration"]
    assert sorted(calibration.successful_couplings()) == ["0-1", "4-5", "5-4"]


def test_the_preview_describes_automatic_groups_of_the_listed_pairs(
    saved_flow: dict[str, Any],
    test_client: TestClient,
) -> None:
    response = test_client.get(
        f"/flows/{FLOW_NAME}/execution-plan", headers=HEADERS, params={"chip_id": CHIP_ID}
    )
    assert response.status_code == 200, response.text
    plan = response.json()

    assert plan["status"] == "resolved"
    assert plan["target_override_allowed"] is True
    [run] = plan["runs"]
    [step] = run["steps"]
    assert step["type"] == "TwoQubit"
    assert step["schedule"] == "automatic"
    assert step["rounds"] == []
    assert "every listed directed pair" in step["summary"]
    assert "At most 10 pairs run at once" in step["summary"]


def test_without_pairs_the_run_fails_before_calibrating(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
    task_runs: TaskRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="Specify coupling_pairs"):
        _execute(test_client, coordinator, monkeypatch, {})

    assert _cross_resonance(task_runs) == []


def test_unknown_pairs_are_rejected_before_dispatch(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
) -> None:
    response = test_client.post(
        f"/flows/{FLOW_NAME}/execute",
        headers=HEADERS,
        json={"target_override": {"coupling_pairs": [["0", "63"]]}},
    )

    assert response.status_code == 400
    assert "0-63" in response.json()["detail"]
    assert coordinator.runs == []


def test_pairs_sharing_a_qubit_or_a_mux_never_run_together(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
    task_runs: TaskRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0-1 and 1-0 share both qubits, 0-1 and 2-3 the resources of MUX 0; 4-5 is on MUX 1,
    which the emulator chip wires to a box of its own, so it runs alongside them."""
    pairs = [["0", "1"], ["1", "0"], ["2", "3"], ["4", "5"]]
    _execute(test_client, coordinator, monkeypatch, {"target_override": {"coupling_pairs": pairs}})

    assert sorted(_cross_resonance(task_runs)) == ["0-1", "1-0", "2-3", "4-5"]
    for first, second in (("0-1", "1-0"), ("0-1", "2-3"), ("1-0", "2-3")):
        cr = "CheckCrossResonance"
        assert not task_runs.together((cr, first), (cr, second)), (first, second)
    # Each pair runs its calls in order, one after another.
    for pair in ("0-1", "4-5"):
        order = [name for name, target in task_runs.started if target == pair]
        assert order[:2] == ["CheckCrossResonance", "CreateZX90"]
    # What may run together does: 4-5 ran alongside a pair of MUX 0.
    assert any(
        task_runs.together(("CheckCrossResonance", "4-5"), (name, pair))
        for name, pair in task_runs.spans
        if pair != "4-5"
    )


def test_unknown_saved_pairs_stop_the_run_before_any_pair(
    saved_flow: dict[str, Any],
    test_client: TestClient,
    coordinator: _RecordingCoordinator,
    task_runs: TaskRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match=r"Coupling pairs not found on chip .*\['0-63'\]"):
        _execute(
            test_client,
            coordinator,
            monkeypatch,
            {"parameters": {"coupling_pairs": [["0", "1"], ["0", "63"]]}},
        )

    assert _cross_resonance(task_runs) == []
