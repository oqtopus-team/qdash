"""The worker refuses a plan run that differs from its approved plan, before any reservation."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from qdash.datamodel.calibration_plan import (
    ApprovedCalibrationPlan,
    canonical_json,
    content_differences,
    materialize_default_tasks,
    review_content,
    review_digest,
    review_steps,
)
from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecTargets
from qdash.datamodel.task_call import TaskCall, calls_json
from qdash.workflow.service.flows import calibration_run_flow
from qdash.workflow.service.plan_approval import (
    ApprovedPlanCheck,
    PlanApprovalMismatch,
    check_dispatched_plan,
    observed_review_steps,
)
from qdash.workflow.service.spec_conversion import resolve_target_qids
from tests.qdash.workflow.service.test_calib_session import (  # noqa: F401 - fixtures
    IncrementingExecutionCounterRepository,
    _session,
    chips_without_topology,
    mock_flow_session_deps,
    run_execution_env,
)
from tests.qdash.workflow.service.test_calibration_run_flow import EVERY_STEP

if TYPE_CHECKING:
    from pathlib import Path

ONE_QUBIT_CHECK_CALLS = [
    TaskCall(name="CheckRabi"),
    TaskCall(name="CreateHPIPulse"),
    TaskCall(name="CreatePIPulse"),
]
# A step may run one task twice; distinct call IDs tell the runs apart.
ONE_QUBIT_FULL_CALLS = [
    TaskCall(name="CheckRabi", call_id="rabi_check"),
    TaskCall(name="CreateHPIPulse", call_id="hpi_pulse_check"),
    TaskCall(name="CreatePIPulse", call_id="pi_pulse_check"),
    TaskCall(name="CheckRabi", call_id="rabi"),
    TaskCall(name="CreateHPIPulse", call_id="hpi_pulse"),
    TaskCall(name="CheckHPIPulse"),
    TaskCall(name="CreatePIPulse", call_id="pi_pulse"),
    TaskCall(name="CheckPIPulse"),
    TaskCall(name="CreateDRAGHPIPulse"),
    TaskCall(name="CheckDRAGHPIPulse"),
    TaskCall(name="CreateDRAGPIPulse"),
    TaskCall(name="CheckDRAGPIPulse"),
    TaskCall(name="ReadoutClassification"),
    TaskCall(name="CheckT1Average"),
    TaskCall(name="CheckT2EchoAverage"),
    TaskCall(name="Check1QGateCoherenceLimit"),
    TaskCall(name="RandomizedBenchmarking"),
    TaskCall(name="X90InterleavedRandomizedBenchmarking"),
]
TWO_QUBIT_CALLS = [
    TaskCall(name="CheckCrossResonance"),
    TaskCall(name="CreateZX90"),
    TaskCall(name="CheckZX90"),
    TaskCall(name="CheckBellState"),
    TaskCall(name="CheckBellStateTomography"),
    TaskCall(name="Check2QGateCoherenceLimit"),
    TaskCall(name="ZX90InterleavedRandomizedBenchmarking"),
]

# BringUp runs its catalog defaults until the plan writes them out; the other
# steps list their calls themselves.
DEFAULT_STEPS: list[dict[str, Any]] = [
    {"type": "ConfigureAll"},
    {"type": "BringUp", "step_id": "bringup_default"},
    {
        "type": "OneQubit",
        "step_id": "check_default",
        "tasks": [{"name": "Configure"}, *calls_json(ONE_QUBIT_CHECK_CALLS)],
    },
    {"type": "OneQubit", "step_id": "fine_default", "tasks": calls_json(ONE_QUBIT_FULL_CALLS)},
    {"type": "GenerateCRSchedule"},
    {"type": "TwoQubit", "step_id": "two_default", "tasks": calls_json(TWO_QUBIT_CALLS)},
    {
        "type": "TwoQubit",
        "step_id": "manual_zx",
        "tasks": [{"name": "CreateZX90"}],
        "execution_mode": "manual",
        "rounds": [[["0", "1"]]],
    },
]


def _spec(steps: list[dict[str, Any]], **fields: Any) -> CalibrationSpec:
    return materialize_default_tasks(
        CalibrationSpec.model_validate(
            {"spec_version": 4, "targets": {"qids": ["0", "1"]}, "steps": steps, **fields}
        )
    )


def _approved(spec: CalibrationSpec, qids: list[str]) -> ApprovedCalibrationPlan:
    review = review_content(
        chip_id="chip-1", backend_name="qubex_emulator", spec=spec, target_qids=qids
    )
    return ApprovedCalibrationPlan(
        plan_id="cpp-1", review_digest=review_digest(review), review=review
    )


def _check(approved: ApprovedCalibrationPlan, spec: CalibrationSpec, **observed: Any) -> None:
    ApprovedPlanCheck(approved)(
        qids=observed.pop("qids", ["0", "1"]),
        spec=spec,
        default_run_parameters=observed.pop("default_run_parameters", {}),
        task_parameters=observed.pop("task_parameters", {}),
    )


MANUAL_STEPS: list[dict[str, Any]] = [
    {
        "type": "OneQubit",
        "step_id": "manual_t1",
        "tasks": [{"name": "CheckT1", "on_failure": "continue"}],
        "execution_mode": "manual",
        "rounds": [["0"], ["1"]],
    },
    {"type": "FilterByStatus", "step": "manual_t1"},
    {"type": "Barrier"},
    {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}], "execution_mode": "sequential"},
]


AUTO_STEPS: list[dict[str, Any]] = [
    {"type": "BringUp", "execution_mode": "auto"},
    {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}], "execution_mode": "auto"},
    {"type": "TwoQubit", "tasks": [{"name": "CreateZX90"}], "execution_mode": "auto"},
]
"""``auto`` is approved, and checked, as the mode the spec names."""


@pytest.mark.parametrize("steps", [EVERY_STEP, DEFAULT_STEPS, MANUAL_STEPS, AUTO_STEPS])
def test_the_worker_rebuilds_the_review_of_every_step_type(steps: list[dict[str, Any]]) -> None:
    spec = _spec(steps)
    # Equal as canonical JSON, not only as Python values: no int/float/bool drift.
    approved = _approved(spec, ["0", "1"])
    assert canonical_json(observed_review_steps(spec)) == canonical_json(approved.review["steps"])
    _check(approved, spec)


def test_materialized_defaults_name_every_call() -> None:
    spec = _spec(DEFAULT_STEPS)
    assert all(
        getattr(step, "tasks", None)
        for step in spec.steps
        if step.type not in ("GenerateCRSchedule", "ConfigureAll")
    )
    # The explicit Configure call keeps its default call id and appears once.
    check = review_steps(spec)[2]
    assert check["kind"] == "calibration"
    assert check["calls"][0]["call_id"] == "Configure"
    assert [call["name"] for call in check["calls"]].count("Configure") == 1


def test_a_step_that_differs_from_the_approved_one_is_refused() -> None:
    approved = _approved(_spec(DEFAULT_STEPS), ["0", "1"])
    bringup = {**DEFAULT_STEPS[1], "tasks": [{"name": "CheckRabi"}]}
    running = _spec([DEFAULT_STEPS[0], bringup, *DEFAULT_STEPS[2:]])
    with pytest.raises(PlanApprovalMismatch, match=r"steps \(first at step 2\)"):
        _check(approved, running)


def test_a_target_expansion_that_differs_is_refused() -> None:
    spec = _spec(EVERY_STEP)
    approved = _approved(spec, ["0", "1"])
    # The same qubits in another order and form are the same targets.
    _check(approved, spec, qids=["1", "0"])
    with pytest.raises(PlanApprovalMismatch, match="target_qids"):
        _check(approved, spec, qids=["0", "1", "2"])


def test_run_defaults_the_approval_did_not_show_are_refused() -> None:
    spec = _spec(EVERY_STEP, default_run_parameters={"shots": 1024})
    approved = _approved(spec, ["0", "1"])
    _check(approved, spec, default_run_parameters={"shots": {"value": 1024}})
    with pytest.raises(PlanApprovalMismatch, match="default_run_parameters"):
        _check(
            approved,
            spec,
            default_run_parameters={"shots": {"value": 1024}, "interval": {"value": 1}},
        )


def test_the_dispatched_spec_and_digest_must_be_the_approved_ones() -> None:
    spec = _spec(EVERY_STEP)
    approved = _approved(spec, ["0", "1"])
    dumped = spec.model_dump(mode="json", exclude_none=True)
    check_dispatched_plan(approved, chip_id="chip-1", backend_name="qubex_emulator", spec=dumped)
    with pytest.raises(PlanApprovalMismatch, match="spec"):
        check_dispatched_plan(
            approved,
            chip_id="chip-1",
            backend_name="qubex_emulator",
            spec={**dumped, "tags": ["x"]},
        )
    with pytest.raises(PlanApprovalMismatch, match="backend_name"):
        check_dispatched_plan(approved, chip_id="chip-1", backend_name="qubex", spec=dumped)
    tampered = approved.model_copy(update={"review": {**approved.review, "target_qids": ["9"]}})
    with pytest.raises(PlanApprovalMismatch, match="review digest"):
        check_dispatched_plan(
            tampered, chip_id="chip-1", backend_name="qubex_emulator", spec=dumped
        )


@pytest.mark.parametrize(("approved", "observed"), [(False, 0), (True, 1), (0, False)])
def test_a_boolean_that_became_a_number_is_a_difference(approved: Any, observed: Any) -> None:
    # Python equality treats false and 0 as equal; the digest and the comparison do not.
    assert approved == observed
    top = content_differences(
        {"task_parameters": {"CheckT1": {"flag": approved}}},
        {"task_parameters": {"CheckT1": {"flag": observed}}},
    )
    assert top == ["task_parameters"]
    step = {"index": 1, "kind": "transform", "settings": {"inverse": approved}}
    nested = content_differences(
        {"steps": [step, step]},
        {"steps": [step, {**step, "settings": {"inverse": observed}}]},
    )
    assert nested == ["steps (first at step 2)"]
    assert content_differences({"steps": [step]}, {"steps": [dict(step)]}) == []


def test_the_worker_refuses_a_setting_whose_json_type_changed() -> None:
    spec = _spec(EVERY_STEP, task_parameters={"CheckT1": {"run": {"shots": 1}}})
    approved = _approved(spec, ["0", "1"])
    params = approved.review["task_parameters"]
    _check(approved, spec, task_parameters=params)
    changed = canonical_json(params).replace(":1", ":true", 1)
    assert changed != canonical_json(params)
    with pytest.raises(PlanApprovalMismatch, match="task_parameters"):
        _check(approved, spec, task_parameters=json.loads(changed))


def test_a_dispatched_spec_with_a_boolean_for_a_number_is_refused() -> None:
    spec = _spec(EVERY_STEP, default_run_parameters={"shots": 1})
    approved = _approved(spec, ["0", "1"])
    dumped = spec.model_dump(mode="json", exclude_none=True)
    swapped = {**dumped, "default_run_parameters": {"shots": True}}
    assert swapped == dumped  # equal as Python values
    with pytest.raises(PlanApprovalMismatch, match="spec"):
        check_dispatched_plan(
            approved, chip_id="chip-1", backend_name="qubex_emulator", spec=swapped
        )


def _run_flow(monkeypatch: pytest.MonkeyPatch, raw_spec: dict[str, Any], **kwargs: Any) -> Any:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(calibration_run_flow, "get_run_logger", MagicMock)
    monkeypatch.setattr(
        calibration_run_flow,
        "resolve_calib_context",
        MagicMock(return_value=SimpleNamespace(backend_name="qubex_emulator", project_id="p")),
    )

    def settings(context: Any, **fields: Any) -> dict[str, Any]:
        captured.update(fields)
        return fields

    run = MagicMock()
    monkeypatch.setattr(calibration_run_flow, "workflow_settings", settings)
    monkeypatch.setattr(calibration_run_flow, "run_spec_calibration_with_runtime", run)
    body = getattr(calibration_run_flow.calibration_run, "fn", calibration_run_flow.calibration_run)
    body(username="alice", chip_id="chip-1", spec=raw_spec, **kwargs)
    return captured, run


def test_the_flow_checks_an_approved_plan_and_uses_only_its_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = _spec(EVERY_STEP, name="nightly")
    approved = _approved(spec, ["0", "1"])
    raw = spec.model_dump(mode="json", exclude_none=True)
    captured, run = _run_flow(monkeypatch, raw, approved_plan=approved.model_dump())
    assert captured["saved_flow_name"] is None
    assert captured["note"]["pipeline"]["plan"] == {
        "plan_id": "cpp-1",
        "review_digest": approved.review_digest,
    }
    check = run.call_args.kwargs["approved_plan"]
    assert isinstance(check, ApprovedPlanCheck)
    assert check.approved == approved

    # A spec run passes no check and keeps the saved flow's defaults.
    captured, run = _run_flow(monkeypatch, raw)
    assert "saved_flow_name" not in captured
    assert run.call_args.kwargs["approved_plan"] is None


def test_the_flow_refuses_a_spec_that_is_not_the_approved_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = _spec(EVERY_STEP)
    approved = _approved(spec, ["0", "1"])
    raw = {**spec.model_dump(mode="json", exclude_none=True), "tags": ["swapped"]}
    with pytest.raises(PlanApprovalMismatch):
        _run_flow(monkeypatch, raw, approved_plan=approved.model_dump())


TRANSFORM_SPEC = CalibrationSpec.model_validate(
    {"spec_version": 4, "targets": {"qids": ["0"]}, "steps": [{"type": "GenerateCRSchedule"}]}
)


@pytest.fixture
def spec_runs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The qubits of each V2 run that got past its checks; nothing runs."""
    from qdash.workflow.service import spec_runner

    started: list[list[str]] = []

    def execute(self: Any, qids: list[str], run_note: Any) -> None:
        started.append(list(qids))

    monkeypatch.setattr(spec_runner._SpecRun, "execute", execute)
    return started


def _transform_plan(qids: list[str]) -> ApprovedPlanCheck:
    review = review_content(
        chip_id="chip-1", backend_name="qubex_emulator", spec=TRANSFORM_SPEC, target_qids=qids
    )
    return ApprovedPlanCheck(
        ApprovedCalibrationPlan(plan_id="cpp-1", review_digest=review_digest(review), review=review)
    )


def _owner(env: Any) -> Any:
    return _session(
        username="alice",
        chip_id="chip-1",
        project_id="project-1",
        flow_name="nightly",
        lock_repo=env.lock,
        counter_repo=IncrementingExecutionCounterRepository(2),
    )


def _run_transform_spec(session: Any, approved_plan: ApprovedPlanCheck) -> Any:
    from qdash.workflow.service.spec_runner import run_spec_steps

    return run_spec_steps(session, TRANSFORM_SPEC, approved_plan=approved_plan)


def test_a_mismatch_stops_the_run_before_any_reservation_or_execution(
    run_execution_env: Any,  # noqa: F811
    spec_runs: list[list[str]],
) -> None:
    env = run_execution_env
    session = _owner(env)
    with pytest.raises(PlanApprovalMismatch, match="target_qids"):
        _run_transform_spec(session, _transform_plan(["1"]))
    assert env.lock.try_lock_calls == []
    assert env.records == []
    assert spec_runs == []


def test_a_matching_plan_runs(
    run_execution_env: Any,  # noqa: F811
    spec_runs: list[list[str]],
) -> None:
    env = run_execution_env
    session = _owner(env)
    _run_transform_spec(session, _transform_plan(["0"]))
    assert env.lock.try_lock_calls == ["exec-reserved"]
    assert spec_runs == [["0"]]
    assert env.lock.locked is False


@pytest.fixture
def wired_muxes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """MUXes 0 and 1 of the chip, wired."""
    row = "  - mux: {0}\n    ctrl: [C{0}-1, C{0}-2, C{0}-3, C{0}-4]\n    read_out: R{0}-1\n"
    path = tmp_path / "wiring.yaml"
    path.write_text("chip-1:\n" + "".join(row.format(mux) for mux in range(2)))
    monkeypatch.setattr(
        "qdash.workflow.planning.wiring.declared_wiring_path", lambda *args, **kwargs: path
    )


@pytest.mark.parametrize(
    "override",
    [
        CalibrationSpecTargets(mux_ids=[0, 1], exclude_qids=["4", "5", "6", "7"]),
        CalibrationSpecTargets(qids=["0", "1", "2", "3"]),
    ],
    ids=["another_mux", "qubits"],
)
@pytest.mark.usefixtures("wired_muxes")
def test_other_targets_of_the_same_qubits_are_refused_before_any_reservation(
    run_execution_env: Any,  # noqa: F811
    spec_runs: list[list[str]],
    override: CalibrationSpecTargets,
) -> None:
    """A ConfigureAll configures the MUXes its targets name, and a BringUp runs listed qubits
    without its MUX schedule, so the same qubits in another form are another run."""
    from qdash.workflow.service.spec_runner import run_spec_steps

    env = run_execution_env
    qids = ["0", "1", "2", "3"]
    spec = _spec(
        [{"type": "ConfigureAll"}, {"type": "BringUp", "execution_mode": "auto"}],
        targets={"mux_ids": [0]},
    )
    check = ApprovedPlanCheck(_approved(spec, qids))
    session = _owner(env)
    assert resolve_target_qids(override, "chip-1", mux_mapping=session.mux_mapping) == qids

    with pytest.raises(PlanApprovalMismatch, match=r"it differs in targets\."):
        run_spec_steps(session, spec.model_copy(update={"targets": override}), approved_plan=check)
    assert env.lock.try_lock_calls == []
    assert spec_runs == []

    run_spec_steps(session, spec, approved_plan=check)
    assert env.lock.try_lock_calls == ["exec-reserved"]
    assert spec_runs == [qids]


@pytest.mark.parametrize(
    ("targets", "override"),
    [
        (
            {"qids": ["0", "1"], "mux_ids": [], "pairs": []},
            CalibrationSpecTargets(mux_ids=[0], exclude_qids=["2", "3"]),
        ),
        ({"mux_ids": [0], "qids": [], "pairs": []}, CalibrationSpecTargets(qids=["0", "1"])),
        (
            {"pairs": [["0", "1"]], "qids": [], "mux_ids": []},
            CalibrationSpecTargets(qids=["0", "1"]),
        ),
    ],
    ids=["qids", "mux_ids", "pairs"],
)
def test_unused_empty_target_kinds_are_no_difference(
    targets: dict[str, Any], override: CalibrationSpecTargets
) -> None:
    spec = _spec([{"type": "ConfigureAll"}], targets=targets)
    approved = _approved(spec, ["0", "1"])
    assert approved.review["spec"]["targets"].items() >= targets.items()

    _check(approved, spec)
    with pytest.raises(PlanApprovalMismatch, match="targets"):
        _check(approved, spec.model_copy(update={"targets": override}))


def test_approved_content_without_targets_is_refused() -> None:
    spec = _spec(EVERY_STEP)
    review = {**_approved(spec, ["0", "1"]).review, "spec": {}}
    approved = ApprovedCalibrationPlan(
        plan_id="cpp-1", review_digest=review_digest(review), review=review
    )
    with pytest.raises(PlanApprovalMismatch, match="targets"):
        _check(approved, spec)


def test_pipeline_flow_advertises_the_approved_plan_contract() -> None:
    """The ``approved_plan`` parameter's schema names the contract the API requires.

    Prefect builds a deployment's parameter schema from the signature with pydantic, so the
    key reaches the registered deployment (``FlowService.approved_plan_deployment``).
    """
    import typing

    from pydantic import create_model

    from qdash.api.services.flow.dispatch import approved_plan_contract
    from qdash.datamodel.calibration_plan import APPROVED_PLAN_CONTRACT

    hints = typing.get_type_hints(calibration_run_flow.calibration_run, include_extras=True)
    fields: dict[str, Any] = {"approved_plan": (hints["approved_plan"], None)}
    model = create_model("Parameters", **fields)
    schema = model.model_json_schema()
    assert approved_plan_contract(schema) == APPROVED_PLAN_CONTRACT
    assert schema["properties"]["approved_plan"]["default"] is None
