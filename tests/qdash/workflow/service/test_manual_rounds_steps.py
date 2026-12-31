"""Steps with execution_mode="manual" run their rounds exactly as written.

Workflow Core V2 runs the rounds (``tests/qdash/workflow/engine/test_v2_graph.py`` and
``test_manual_rounds_emulator_e2e``); the steps check them against the chip before the run
starts and against their current qubits when they start.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.common.manual_rounds import ManualRoundsError
from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.datamodel.flow_targets import FlowTargetOverride
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service._internal import round_checks
from qdash.workflow.service._internal.flow_targets import override_run
from qdash.workflow.service._internal.run_resources import plan_run_resources
from qdash.workflow.service._internal.spec_builder import build_steps
from qdash.workflow.service.steps import FilterByStatus, OneQubit, TwoQubit
from qdash.workflow.service.steps.sequence import StepContext
from qdash.workflow.service.targets import QubitTargets

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime import CalibrationRuntime

RABI = [TaskCall(name="CheckRabi")]
CR = [TaskCall(name="CheckCrossResonance")]
WIRING = [
    {"mux": mux, "ctrl": [f"Q{mux}A-2"], "read_out": f"Q{mux}A-1", "read_in": f"Q{mux}A-0"}
    for mux in range(8)
]
COUPLINGS = {"0-1", "1-0", "4-5", "8-9", "12-13", "16-17", "20-21", "24-25", "28-29"}
ONE_QUBIT_ROUNDS = [["0", "8"], ["1", "9"]]
PAIR_ROUNDS = [[("0", "1"), ("4", "5")], [("8", "9")]]


@pytest.fixture
def chip(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chip's wiring is :data:`WIRING` and its couplings :data:`COUPLINGS`."""
    monkeypatch.setattr(round_checks, "chip_wiring", lambda chip_id, mux_mapping=None, **_: WIRING)
    monkeypatch.setattr(round_checks, "chip_coupling_ids", lambda project, chip: COUPLINGS)


def _session() -> CalibrationRuntime:
    session = SimpleNamespace(
        chip_id="chip",
        backend_name="qubex",
        project_id="project",
        # A chip without a topology: the session pins the legacy MUX layout.
        mux_mapping=MuxMapping.legacy(),
    )
    return cast("CalibrationRuntime", session)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------

ONE_QUBIT_BUILDERS = {
    "default_step_id": lambda **kw: OneQubit(tasks=RABI, **kw),
    "named_step_id": lambda **kw: OneQubit(step_id="rabi_rounds", tasks=RABI, **kw),
}
TWO_QUBIT_BUILDERS = {
    "default_step_id": lambda **kw: TwoQubit(tasks=CR, **kw),
    "named_step_id": lambda **kw: TwoQubit(step_id="cr_rounds", tasks=CR, **kw),
}


@pytest.mark.parametrize("build", ONE_QUBIT_BUILDERS.values(), ids=ONE_QUBIT_BUILDERS)
def test_one_qubit_steps_take_manual_rounds(build: Any) -> None:
    step = build(execution_mode="manual", rounds=(("0", "8"), ["1", "9"]))
    assert step.rounds == ONE_QUBIT_ROUNDS
    with pytest.raises(ManualRoundsError, match="requires rounds"):
        build(execution_mode="manual")
    # Rounds alone, or with "auto", run as written.
    assert build(rounds=ONE_QUBIT_ROUNDS).execution_mode == "manual"
    assert build(execution_mode="auto", rounds=ONE_QUBIT_ROUNDS).execution_mode == "manual"
    with pytest.raises(ValueError, match="rounds is only accepted"):
        build(execution_mode="parallel_by_mux", rounds=ONE_QUBIT_ROUNDS)
    with pytest.raises(ValueError, match="Unknown execution_mode 'manaul'"):
        build(execution_mode="manaul", rounds=ONE_QUBIT_ROUNDS)
    with pytest.raises(ManualRoundsError, match="qubit 8 already runs in round 1"):
        build(execution_mode="manual", rounds=[["0", "8"], ["8"]])


@pytest.mark.parametrize("build", TWO_QUBIT_BUILDERS.values(), ids=TWO_QUBIT_BUILDERS)
def test_two_qubit_steps_take_manual_rounds(build: Any) -> None:
    assert build().execution_mode == "automatic"
    step = build(execution_mode="manual", rounds=[[["0", "1"], ("4", "5")], [("8", "9")]])
    assert step.rounds == PAIR_ROUNDS
    with pytest.raises(ValueError, match="max_parallel_ops only caps automatic CR groups"):
        build(execution_mode="manual", rounds=PAIR_ROUNDS, max_parallel_ops=10)
    # Rounds alone, or with "auto", run as written.
    assert build(rounds=PAIR_ROUNDS).execution_mode == "manual"
    assert build(execution_mode="auto", rounds=PAIR_ROUNDS).execution_mode == "manual"
    with pytest.raises(ValueError, match="Unknown execution_mode 'scheduled'"):
        build(execution_mode="scheduled")
    with pytest.raises(ManualRoundsError, match="a pair needs two different qubits"):
        build(execution_mode="manual", rounds=[[("3", "3")]])


def test_manual_one_qubit_steps_connect_in_isolated_workers() -> None:
    step = OneQubit(tasks=RABI, execution_mode="manual", rounds=ONE_QUBIT_ROUNDS)
    assert step.connect_parent_backend is False


# ---------------------------------------------------------------------------
# One-qubit execution
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Two-qubit execution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [
        OneQubit(tasks=RABI, execution_mode="manual", rounds=ONE_QUBIT_ROUNDS),
        TwoQubit(tasks=CR, execution_mode="manual", rounds=PAIR_ROUNDS),
    ],
    ids=["one_qubit", "two_qubit"],
)
def test_the_step_runtime_never_runs_manual_rounds(step: Any) -> None:
    with pytest.raises(RuntimeError, match="Workflow Core V2"):
        step.execute(_session(), QubitTargets(["0"]), StepContext())


# ---------------------------------------------------------------------------
# Checks when the step starts
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("chip")
def test_qubit_rounds_must_name_exactly_the_current_qubits() -> None:
    step = OneQubit(tasks=RABI, execution_mode="manual", rounds=ONE_QUBIT_ROUNDS)

    step.check_candidates(_session(), ["0", "1", "8", "9"])
    with pytest.raises(ManualRoundsError, match="current qubits 2, 3 are in no round"):
        step.check_candidates(_session(), ["0", "1", "2", "3", "8", "9"])
    # A filtered-out qubit fails instead of being dropped.
    with pytest.raises(ManualRoundsError, match=r"round 2 \(9\): qubit 9 is not among"):
        step.check_candidates(_session(), ["0", "1", "8"])


@pytest.mark.usefixtures("chip")
def test_hardware_conflicts_fail_before_the_run_and_when_the_step_starts() -> None:
    step = OneQubit(tasks=RABI, execution_mode="manual", rounds=[["0", "1"]])

    with pytest.raises(ManualRoundsError, match="qubits 0 and 1 share MUX 0"):
        step.preflight(_session())
    with pytest.raises(ManualRoundsError, match="qubits 0 and 1 share MUX 0"):
        step.check_candidates(_session(), ["0", "1"])


@pytest.mark.usefixtures("chip")
def test_reversed_or_unknown_pairs_fail_before_the_run() -> None:
    step = TwoQubit(tasks=CR, execution_mode="manual", rounds=[[("5", "4")]])

    with pytest.raises(ManualRoundsError, match=r"5-4 is not a coupling.*4-5 is"):
        step.preflight(_session())


@pytest.mark.usefixtures("chip")
def test_pair_qubits_outside_the_current_qubits_fail() -> None:
    step = TwoQubit(tasks=CR, execution_mode="manual", rounds=PAIR_ROUNDS)

    step.check_candidates(_session(), ["0", "1", "4", "5", "8", "9", "12"])
    # Fewer than two candidates never skips the step silently.
    with pytest.raises(ManualRoundsError, match="qubit 1 of 0-1"):
        step.check_candidates(_session(), ["0"])


def test_automatic_steps_check_nothing_when_they_start() -> None:
    OneQubit(tasks=RABI).check_candidates(_session(), [])
    TwoQubit(tasks=CR).check_candidates(_session(), [])


# ---------------------------------------------------------------------------
# Pipeline integration
# ---------------------------------------------------------------------------


def test_target_overrides_never_replace_manual_rounds() -> None:
    steps = [TwoQubit(tasks=CR, execution_mode="manual", rounds=PAIR_ROUNDS)]
    for override in (
        FlowTargetOverride(qids=["0", "1"]),
        FlowTargetOverride(coupling_pairs=[["0", "1"]]),
    ):
        with pytest.raises(ValueError, match=r"Target overrides are not accepted.*two_qubit"):
            override_run(QubitTargets(["0"]), steps, override)
    # Without an override the steps pass through untouched.
    assert override_run(QubitTargets(["0"]), steps, None)[1] == steps


def test_pipeline_specs_build_manual_steps() -> None:
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": ["0", "1", "8", "9"]},
            "steps": [
                {
                    "type": "OneQubit",
                    "tasks": [{"name": "CheckRabi"}],
                    "execution_mode": "manual",
                    "rounds": ONE_QUBIT_ROUNDS,
                },
                {
                    "type": "OneQubit",
                    "step_id": "one_qubit_check",
                    "tasks": [{"name": "CheckRabi"}],
                    "execution_mode": "manual",
                    "rounds": [["8"]],
                },
                {
                    "type": "TwoQubit",
                    "tasks": [{"name": "CheckCrossResonance"}],
                    "execution_mode": "manual",
                    "rounds": [[["0", "1"]], [["8", "9"]]],
                },
                {
                    "type": "TwoQubit",
                    "step_id": "two_qubit_full",
                    "tasks": [{"name": "CheckCrossResonance"}],
                    "max_parallel_ops": 4,
                },
            ],
        }
    )
    first, second, pairs, full = build_steps(spec)
    assert isinstance(first, OneQubit) and first.rounds == ONE_QUBIT_ROUNDS
    assert isinstance(second, OneQubit) and second.rounds == [["8"]]
    assert second.resolved_step_id == "one_qubit_check"
    assert isinstance(pairs, TwoQubit)
    assert pairs.rounds == [[("0", "1")], [("8", "9")]] and pairs.max_parallel_ops is None
    assert isinstance(full, TwoQubit) and full.resolved_step_id == "two_qubit_full"
    assert full.execution_mode == "automatic" and full.max_parallel_ops == 4


def test_manual_rounds_are_part_of_the_hardware_reservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[list[str]] = []
    mappings: list[Any] = []

    def scope(
        chip_id: str,
        parameters: dict[str, Any],
        *,
        wiring_path: Any = None,
        mux_mapping: Any = None,
    ) -> Any:
        from qdash.common.execution_resources import ExecutionResourceScope

        requested.append(list(parameters.get("qids", [])))
        mappings.append(mux_mapping)
        return ExecutionResourceScope(chip_id, tuple(f"q{q}" for q in parameters["qids"]))

    monkeypatch.setattr(
        "qdash.workflow.service._internal.run_resources.resolve_execution_resource_scope",
        scope,
    )
    steps = [
        FilterByStatus(),
        TwoQubit(tasks=CR, execution_mode="manual", rounds=PAIR_ROUNDS),
    ]
    mapping = MuxMapping.legacy()
    result = plan_run_resources("chip", QubitTargets(["0"]), steps, mux_mapping=mapping)
    assert requested == [["0"], ["0", "1", "4", "5", "8", "9"]]
    # The rounds reserve hardware with the run's pinned MUX mapping, as the targets do.
    assert mappings == [mapping, mapping]
    assert not result.exclusive


def test_manual_rounds_on_a_backend_without_wiring_keep_the_topology_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database-only backend has no wiring.yaml; its rounds skip only the wiring checks."""
    monkeypatch.setattr(round_checks, "declared_wiring_path", lambda chip_id, backend=None: None)
    monkeypatch.setattr(round_checks, "chip_coupling_ids", lambda project, chip: COUPLINGS)
    session = _session()

    assert round_checks.chip_wiring("chip", session.mux_mapping, backend_name="db-only") is None
    round_checks.check_qubit_rounds(session, (("0", "8"), ("1", "9")), step="rabi")
    round_checks.check_pair_rounds(session, ((("0", "1"), ("4", "5")), (("8", "9"),)), step="cr")
    with pytest.raises(ManualRoundsError, match=r"2-3"):
        round_checks.check_pair_rounds(session, ((("2", "3"),),), step="cr")
