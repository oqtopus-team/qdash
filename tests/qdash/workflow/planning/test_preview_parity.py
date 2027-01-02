"""The API previews a run from the manifest and the planner names the worker lowers it with."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.metadata import EntryPoints
from typing import TYPE_CHECKING

import pytest

from qdash.api.services.flow.plan_preview import build_execution_plan
from qdash.api.services.manual_round_checks import ChipRoundModel
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.common.plugins.manifests import clear_backend_manifest_cache, register_backend_manifest
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BackendSpec,
    IdentityTargetPlanner,
    PluginCompatibilityError,
    PluginSpec,
    TargetPlan,
    TargetPlannerSpec,
    TopologyView,
)
from qdash.workflow.planning import registry
from qdash.workflow.planning.graph import (
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
    preview_spec_target_plans,
)
from qdash.workflow.planning.registry import (
    TargetPlannerRegistrationError,
    register_target_planner,
)
from tests.qdash.workflow.planning.test_scheduling_policies import TASKS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from qdash.api.schemas.flow import ExecutionPlanStep
    from qdash.plugin_sdk import TargetPlanKind, TargetPlanRequest

QUBITS = ("0", "1")
STEPS = {
    "one_qubit": ("OneQubit", "CheckFreq"),
    "bringup": ("BringUp", "CheckFreq"),
    "two_qubit": ("TwoQubit", "CheckCR"),
}


class LabPlanner:
    """Runs its targets one group after another: each target is a group of its own."""

    name: str = "lab-planner"
    supported_kinds: frozenset[str] = frozenset({"one_qubit", "bringup", "two_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        targets = request.candidate_targets
        if not targets:
            two_qubit = request.operation_kind == "two_qubit"
            targets = ("0-1",) if two_qubit else tuple(sorted(request.candidate_qids))
        return TargetPlan(targets, ordering_groups=tuple((target,) for target in targets))


@pytest.fixture(autouse=True)
def isolated_registries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(registry, "_registered_planners", {})
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    clear_backend_manifest_cache()
    yield
    clear_plugin_registry_cache()
    clear_backend_manifest_cache()


def _install(
    manifest: BackendManifest | None = None, planner: TargetPlannerSpec | None = None
) -> None:
    register_plugin(
        PluginSpec(
            id="lab",
            name="Lab",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=()
            if manifest is None
            else (BackendSpec(name="lab", adapter="lab_missing:Backend", manifest=manifest),),
            target_planners=() if planner is None else (planner,),
        )
    )


def _manifest(
    kind: TargetPlanKind, planner: str, sdk_api_version: str | None = None
) -> BackendManifest:
    return BackendManifest(
        name="lab", default_target_planners={kind: planner}, sdk_api_version=sdk_api_version
    )


def _preview(kind: str) -> ExecutionPlanStep:
    """The preview of a step that names no planner, after a one-qubit step."""
    step_type, task = STEPS[kind]
    code = f"""
from qdash.calibration import *

def my_flow(username, chip_id):
    session = CalibrationSession.from_context(
        resolve_calib_context(username, chip_id, backend="lab"))
    session.run(MuxTargets([0]), steps=[
        OneQubit(step_id="first", target_planner="identity", tasks=[TaskCall(name="CheckFreq")]),
        {step_type}(step_id="last", tasks=[TaskCall(name="{task}")]),
    ])
"""
    plan = build_execution_plan(
        flow_name="my_flow",
        chip_id="chip",
        updated_at=datetime(2026, 11, 1, tzinfo=UTC),
        code=code,
        function_name="my_flow",
        parameters={},
        chip_model=lambda: ChipRoundModel(wiring=None, coupling_ids=frozenset()),
    )
    assert plan.status == "resolved", plan.reason
    return plan.runs[0].steps[-1]


def _spec_and_planning(kind: str) -> tuple[CalibrationSpec, PlanningContext]:
    step_type, task = STEPS[kind]
    call = {"name": task, "update_calibration_parameters": False}
    first = {
        "type": "OneQubit",
        "step_id": "first",
        "target_planner": "identity",
        "tasks": [{"name": "CheckFreq"}],
    }
    last = {"type": step_type, "step_id": "last", "tasks": [call]}
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": list(QUBITS)}, "steps": [first, last]}
    )
    planning = PlanningContext(
        chip_id="chip",
        candidate_qids=frozenset(QUBITS),
        topology=TopologyView(qubits=QUBITS, couplings=(("0", "1"),)),
        calibration_state={qid: {"qubit_frequency": {"value": 5.0}} for qid in QUBITS},
        backend="lab",
    )
    return spec, planning


def _lowered(kind: str) -> list[CalibrationSegment]:
    spec, planning = _spec_and_planning(kind)
    last = ["0-1"] if kind == "two_qubit" else list(QUBITS)
    segments = lower_calibration_spec(
        spec,
        step_targets={"first": list(QUBITS), "last": last},
        task_registry=TASKS,
        planning=planning,
    )
    found = [segment for segment in segments if isinstance(segment, CalibrationSegment)]
    assert len(found) == len(segments)
    return found


def test_a_registered_manifest_changes_the_preview_and_the_run_alike() -> None:
    _install(_manifest("two_qubit", "identity"))
    register_target_planner("lab-planner", LabPlanner)
    assert _preview("two_qubit").boundary is None
    assert len(_lowered("two_qubit")) == 1

    register_backend_manifest(_manifest("two_qubit", "lab-planner"))

    assert _preview("two_qubit").boundary == "planning"
    assert len(_lowered("two_qubit")) == 2


def test_an_incompatible_manifest_stops_the_preview_and_the_run_alike() -> None:
    _install(_manifest("two_qubit", "identity", sdk_api_version="99.0.0"))

    with pytest.raises(PluginCompatibilityError, match="requires qdash-plugin-sdk API 99") as shown:
        _preview("two_qubit")
    with pytest.raises(PluginCompatibilityError, match="requires qdash-plugin-sdk API 99") as ran:
        _lowered("two_qubit")
    assert str(shown.value) == str(ran.value)


@pytest.mark.parametrize("kind", ["one_qubit", "bringup"])
def test_the_default_planner_of_a_qubit_step_shows_the_groups_it_may_run_in(
    kind: TargetPlanKind,
) -> None:
    _install(_manifest(kind, "lab-planner"))
    register_target_planner("lab-planner", LabPlanner)
    spec, planning = _spec_and_planning(kind)

    step = _preview(kind)
    plans = preview_spec_target_plans(spec, planning=planning)

    assert plans["last"].ordering_groups == (("0",), ("1",))
    # The source names no planner, and qubits never wait for a plan.
    assert (step.target_planner, step.boundary) == (None, None)
    assert len(_lowered(kind)) == 1
    assert "lab-planner, the backend's default planner, selects the qubits" in step.summary
    assert "groups that run one after another. Within a group, " in step.summary


@pytest.mark.parametrize("kind", ["one_qubit", "bringup"])
def test_a_qubit_step_planned_by_identity_shows_no_groups(kind: str) -> None:
    _install(BackendManifest(name="lab"))

    assert "groups" not in _preview(kind).summary


def _register_alias() -> None:
    register_target_planner("lab-planner", IdentityTargetPlanner)


def _publish_alias() -> None:
    _install(planner=TargetPlannerSpec("lab-planner", "qdash.plugin_sdk:IdentityTargetPlanner"))


@pytest.mark.parametrize("add_alias", [_register_alias, _publish_alias])
def test_an_alias_of_identity_cannot_run_without_the_boundary_the_preview_shows(
    add_alias: Callable[[], None],
) -> None:
    add_alias()
    register_backend_manifest(_manifest("two_qubit", "lab-planner"))

    assert _preview("two_qubit").boundary == "planning"
    with pytest.raises(
        TargetPlannerRegistrationError, match=r"'lab-planner' .* builds a planner named 'identity'"
    ):
        _lowered("two_qubit")
