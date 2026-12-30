"""The QM target planner: what a QM step runs, and which targets it hints into one program."""

from __future__ import annotations

import ast
import importlib
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

import qdash.plugin_sdk as plugin_sdk
import qdash_qm.plugin as plugin_module
from qdash.plugin_sdk import ExcludedTarget, TargetPlanRequest, TopologyView, WiringIR
from qdash.workflow.engine.v2_graph import run_target_planner, validate_target_plan
from qdash_qm.backend import QMBackend, adapter
from qdash_qm.plugin import PLUGIN
from qdash_qm.schedulers import QMTargetPlanner

QUBITS = ("0", "1", "2", "3")
TOPOLOGY = TopologyView(qubits=QUBITS, couplings=(("0", "1"), ("1", "2"), ("2", "3"), ("3", "0")))
# Qubits 0 and 1 on FEM 1 of con1, qubit 2 on FEM 2 of con1, qubit 3 on con2.
WIRING = WiringIR(
    qubit_resources={
        "0": ("con1/1/1", "con1/1/2"),
        "1": ("con1/1/3", "con1/1/4"),
        "2": ("con1/2/1",),
        "3": ("con2/1",),
    }
)


def request(
    kind: str = "one_qubit",
    *,
    targets: tuple[str, ...] = (),
    qids: tuple[str, ...] = QUBITS,
    wiring: WiringIR | None = WIRING,
    **options: Any,
) -> TargetPlanRequest:
    # A QM cluster has no MUX: no qubit is in qid_to_mux.
    return TargetPlanRequest(
        "qm-chip",
        kind,  # ty: ignore[invalid-argument-type]
        candidate_targets=targets,
        candidate_qids=frozenset(qids),
        topology=TOPOLOGY,
        wiring=wiring,
        options=options,
    )


def test_a_one_qubit_step_runs_its_candidate_qubits_in_order() -> None:
    plan = run_target_planner(QMTargetPlanner(), request(qids=("3", "1", "0")))

    assert plan.selected_targets == ("0", "1", "3")
    assert plan.priorities == {} and plan.ordering_groups is None


def test_listed_qubits_run_as_listed_unless_they_are_not_candidates() -> None:
    plan = run_target_planner(
        QMTargetPlanner(), request("bringup", targets=("2", "0", "5"), qids=("0", "2"))
    )

    assert plan.selected_targets == ("2", "0")
    assert plan.excluded == (ExcludedTarget("5", "qubits ['5'] are not candidate qubits"),)


def test_a_two_qubit_step_runs_the_couplings_on_candidate_qubits() -> None:
    plan = run_target_planner(QMTargetPlanner(), request("two_qubit", qids=("0", "1", "2")))

    assert plan.selected_targets == ("0-1", "1-2")
    assert {e.target: e.reason for e in plan.excluded} == {
        "2-3": "qubits ['3'] are not candidate qubits",
        "3-0": "qubits ['3'] are not candidate qubits",
    }


def test_listed_couplings_run_as_listed() -> None:
    plan = run_target_planner(QMTargetPlanner(), request("two_qubit", targets=("1-2", "0-1")))

    assert plan.selected_targets == ("1-2", "0-1")


def test_targets_on_one_controller_and_fem_share_a_batch_hint() -> None:
    one = run_target_planner(QMTargetPlanner(), request())
    two = run_target_planner(QMTargetPlanner(), request("two_qubit"))

    assert dict(one.batch_hints) == {
        "0": "qm:con1/1",
        "1": "qm:con1/1",
        "2": "qm:con1/2",
        "3": "qm:con2",
    }
    assert two.batch_hints["0-1"] == "qm:con1/1"
    assert two.batch_hints["1-2"] == "qm:con1/1+con1/2"
    assert one.metadata["batch_groups"] == 3


def test_wiring_tags_and_the_option_name_a_qubit_s_group() -> None:
    tagged = WiringIR(
        qubit_resources=WIRING.qubit_resources, qubit_tags={"2": ("con1-fem1",), "3": ()}
    )

    plan = run_target_planner(
        QMTargetPlanner(), request(wiring=tagged, cluster_of={"3": "con1-fem1"})
    )

    assert plan.batch_hints["2"] == plan.batch_hints["3"] == "qm:con1-fem1"


def test_without_wiring_every_qubit_is_on_the_one_cluster() -> None:
    plan = run_target_planner(QMTargetPlanner(), request(wiring=None))

    assert set(plan.batch_hints.values()) == {"qm:cluster"}


def test_frequency_groups_rank_targets_and_order_them_only_when_strict() -> None:
    groups = {"2": 0, "0": 1}

    ranked = run_target_planner(QMTargetPlanner(), request(frequency_groups=groups))
    strict = run_target_planner(
        QMTargetPlanner(), request(frequency_groups=groups, strict_rounds=True)
    )

    assert ranked.selected_targets == ("2", "0", "1", "3")
    assert dict(ranked.priorities) == {"2": 2, "0": 1}
    assert ranked.ordering_groups is None
    assert strict.ordering_groups == (("2",), ("0",), ("1", "3"))


def test_malformed_options_are_refused() -> None:
    with pytest.raises(TypeError, match="frequency_groups"):
        run_target_planner(QMTargetPlanner(), request(frequency_groups={"0": -1}))
    with pytest.raises(TypeError, match="strict_rounds"):
        run_target_planner(QMTargetPlanner(), request(strict_rounds="yes"))


def test_a_request_offering_nothing_selects_nothing() -> None:
    plan = run_target_planner(QMTargetPlanner(), request("two_qubit", qids=()))

    assert plan.selected_targets == ()


@pytest.mark.parametrize("kind", ["one_qubit", "two_qubit", "bringup"])
def test_every_plan_passes_the_core_checks(kind: str) -> None:
    planner, asked = QMTargetPlanner(), request(kind, frequency_groups={"0": 0})

    assert validate_target_plan(planner, asked, planner.plan(asked)) is not None


def test_the_qm_backend_plans_with_it_by_default() -> None:
    for kind in ("one_qubit", "two_qubit", "bringup"):
        assert isinstance(QMBackend.default_target_planner(kind), QMTargetPlanner)
    assert QMBackend.default_target_planner("custom") is None


def test_the_plugin_spec_registers_it_by_name() -> None:
    [scheduler] = PLUGIN.schedulers
    module, _, attribute = scheduler.target.partition(":")

    assert scheduler.name == QMTargetPlanner.name == "qm-cluster"
    assert getattr(import_module(module), attribute) is QMTargetPlanner


def test_malformed_qubits_are_left_out_and_the_rest_runs() -> None:
    plan = run_target_planner(
        QMTargetPlanner(),
        request(
            targets=("0", "00", "q1", "01", "1-2", "1"), qids=("0", "1", "2", "00", "q1", "01")
        ),
    )

    assert plan.selected_targets == ("0", "1")
    assert {e.target: e.reason for e in plan.excluded} == dict.fromkeys(
        ("00", "q1", "01", "1-2"), "not a qubit ID, such as '0'"
    )


def test_malformed_couplings_are_left_out_and_the_rest_runs() -> None:
    listed = ("0-1", "0-0", "q1-q2", "0-00", "01-1", "0-1-2", "2")

    plan = run_target_planner(QMTargetPlanner(), request("two_qubit", targets=listed))

    assert plan.selected_targets == ("0-1",)
    assert {e.target: e.reason for e in plan.excluded} == dict.fromkeys(
        listed[1:], "not a coupling of two distinct qubit IDs, such as '0-1'"
    )


def test_the_spec_declares_a_target_planner() -> None:
    assert [scheduler.kind for scheduler in PLUGIN.schedulers] == ["target_planner"]


def test_the_backend_imports_the_planner_only_when_asked() -> None:
    # A module-level import would make the backend need a plugin SDK with target planning.
    tree = ast.parse(Path(adapter.__file__).read_text(encoding="utf-8"))

    top_level = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert not {name for name in top_level if name.startswith("qdash_qm.schedulers")}


def test_a_non_ascii_digit_is_no_qubit_id() -> None:
    plan = run_target_planner(QMTargetPlanner(), request(qids=("0", "1", "²")))

    assert plan.selected_targets == ("0", "1")
    assert plan.excluded == (ExcludedTarget("²", "not a qubit ID, such as '0'"),)


@dataclass(frozen=True)
class SchedulerSpecWithoutKind:
    """``SchedulerSpec`` as plugin SDKs before target planning (1.3.0 among them) define it."""

    name: str
    target: str


def test_an_sdk_without_target_planning_loads_the_plugin_without_its_planner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(plugin_sdk, "SchedulerSpec", SchedulerSpecWithoutKind)
    try:
        older = importlib.reload(plugin_module)
        assert older.PLUGIN.schedulers == ()
        assert [backend.name for backend in older.PLUGIN.backends] == ["qm"]
    finally:
        monkeypatch.undo()
        importlib.reload(plugin_module)
    assert [scheduler.name for scheduler in plugin_module.PLUGIN.schedulers] == ["qm-cluster"]


def test_a_qm_spec_lowers_and_previews_with_the_backend_s_planner() -> None:
    from qdash.datamodel.calibration_spec import CalibrationSpec
    from qdash.workflow.engine.v2_graph import (
        CalibrationSegment,
        PlanningContext,
        lower_calibration_spec,
        preview_spec_target_plans,
    )
    from qdash_qm.tasks.one_qubit_coarse import CheckRabi

    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": list(QUBITS)},
            "steps": [
                {
                    "type": "OneQubit",
                    "step_id": "rabi",
                    "tasks": [{"name": "CheckRabi"}],
                    "execution_mode": "auto",
                },
                {
                    "type": "TwoQubit",
                    "step_id": "cr",
                    "tasks": [{"name": "CheckCR"}],
                    "execution_mode": "auto",
                    "scheduler_options": {"frequency_groups": {"1-2": 0}},
                },
            ],
        }
    )
    # No MUX: the QM backend's default planner hints by controller and FEM.
    planning = PlanningContext(
        chip_id="qm-chip",
        candidate_qids=frozenset(QUBITS) - {"3"},
        topology=TOPOLOGY,
        wiring=WIRING,
        backend=QMBackend,
    )

    plans = preview_spec_target_plans(spec, planning=planning, step_targets={"rabi": QUBITS})

    assert plans["rabi"].selected_targets == ("0", "1", "2")
    assert plans["rabi"].excluded == (ExcludedTarget("3", "qubits ['3'] are no longer candidates"),)
    assert plans["cr"].selected_targets == ("1-2", "0-1")
    assert dict(plans["cr"].batch_hints) == {"0-1": "qm:con1/1", "1-2": "qm:con1/1+con1/2"}
    only_rabi = CalibrationSpec.model_validate(
        {**spec.model_dump(mode="json"), "steps": [spec.model_dump(mode="json")["steps"][0]]}
    )
    [segment] = lower_calibration_spec(
        only_rabi,
        step_targets={"rabi": QUBITS},
        task_registry={"CheckRabi": CheckRabi},
        planning=planning,
    )
    assert isinstance(segment, CalibrationSegment)
    hints = {op.sites[0]: op.batch_hint for op in segment.plan.ops}
    assert hints == {"0": "qm:con1/1", "1": "qm:con1/1", "2": "qm:con1/2"}
