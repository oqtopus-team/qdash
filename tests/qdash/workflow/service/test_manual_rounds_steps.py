"""Steps with execution_mode="manual" run their rounds exactly as written.

Workflow Core V2 runs the rounds (``tests/qdash/workflow/execution/test_graph.py`` and
``test_manual_rounds_emulator_e2e``); the run checks them against the chip before it starts
and against the step's current qubits when the step starts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from pydantic import TypeAdapter

from qdash.common.manual_rounds import ManualRoundsError
from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.calibration_spec import (
    CalibrationSpec,
    CalibrationSpecStep,
    step_manual_rounds,
)
from qdash.datamodel.flow_targets import FlowTargetOverride
from qdash.workflow.service import round_checks
from qdash.workflow.service.flow_targets import override_run
from qdash.workflow.service.spec_conversion import plan_run_resources
from qdash.workflow.service.spec_runner import _check_manual_rounds, _preflight_step
from qdash.workflow.service.targets import QubitTargets

if TYPE_CHECKING:
    from qdash.workflow.service.runtime import CalibrationRuntime

STEPS: TypeAdapter[CalibrationSpecStep] = TypeAdapter(CalibrationSpecStep)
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


def _spec(steps: list[CalibrationSpecStep]) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"qids": ["0"]}, "steps": steps}
    )


def _step(kind: str, **fields: Any) -> CalibrationSpecStep:
    task = {"OneQubit": "CheckRabi", "TwoQubit": "CheckCrossResonance"}[kind]
    return STEPS.validate_python({"type": kind, "tasks": [{"name": task}], **fields})


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("own", [{}, {"step_id": "rabi_rounds"}], ids=["default_id", "named"])
def test_one_qubit_steps_take_manual_rounds(own: dict[str, str]) -> None:
    def build(**fields: Any) -> Any:
        return _step("OneQubit", **own, **fields)

    step = build(execution_mode="manual", rounds=(("0", "8"), ["1", "9"]))
    assert step_manual_rounds(step) == ("qubit", (("0", "8"), ("1", "9")))
    with pytest.raises(ValueError, match="requires rounds"):
        build(execution_mode="manual")
    # Rounds alone, or with "auto", run as written.
    assert build(rounds=ONE_QUBIT_ROUNDS).execution_mode == "manual"
    assert build(execution_mode="auto", rounds=ONE_QUBIT_ROUNDS).execution_mode == "manual"
    with pytest.raises(ValueError, match="rounds is only accepted"):
        build(execution_mode="parallel_by_mux", rounds=ONE_QUBIT_ROUNDS)
    with pytest.raises(ValueError, match="execution_mode"):
        build(execution_mode="manaul", rounds=ONE_QUBIT_ROUNDS)
    with pytest.raises(ValueError, match="qubit 8 already runs in round 1"):
        build(execution_mode="manual", rounds=[["0", "8"], ["8"]])


@pytest.mark.parametrize("own", [{}, {"step_id": "cr_rounds"}], ids=["default_id", "named"])
def test_two_qubit_steps_take_manual_rounds(own: dict[str, str]) -> None:
    def build(**fields: Any) -> Any:
        return _step("TwoQubit", **own, **fields)

    assert build().execution_mode == "automatic"
    step = build(execution_mode="manual", rounds=[[["0", "1"], ("4", "5")], [("8", "9")]])
    assert step_manual_rounds(step) == ("coupling", ((("0", "1"), ("4", "5")), (("8", "9"),)))
    with pytest.raises(ValueError, match="max_parallel_ops only caps automatic CR groups"):
        build(execution_mode="manual", rounds=PAIR_ROUNDS, max_parallel_ops=10)
    # Rounds alone, or with "auto", run as written.
    assert build(rounds=PAIR_ROUNDS).execution_mode == "manual"
    assert build(execution_mode="auto", rounds=PAIR_ROUNDS).execution_mode == "manual"
    with pytest.raises(ValueError, match="execution_mode"):
        build(execution_mode="scheduled")
    with pytest.raises(ValueError, match="a pair needs two different qubits"):
        build(execution_mode="manual", rounds=[[("3", "3")]])


# ---------------------------------------------------------------------------
# Checks before the run and when the step starts
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("chip")
def test_qubit_rounds_must_name_exactly_the_current_qubits() -> None:
    step = _step("OneQubit", rounds=ONE_QUBIT_ROUNDS)

    _check_manual_rounds(_session(), step, ["0", "1", "8", "9"])
    with pytest.raises(ManualRoundsError, match="current qubits 2, 3 are in no round"):
        _check_manual_rounds(_session(), step, ["0", "1", "2", "3", "8", "9"])
    # A filtered-out qubit fails instead of being dropped.
    with pytest.raises(ManualRoundsError, match=r"round 2 \(9\): qubit 9 is not among"):
        _check_manual_rounds(_session(), step, ["0", "1", "8"])


@pytest.mark.usefixtures("chip")
def test_hardware_conflicts_fail_before_the_run_and_when_the_step_starts() -> None:
    step = _step("OneQubit", rounds=[["0", "1"]])

    with pytest.raises(ManualRoundsError, match="qubits 0 and 1 share MUX 0"):
        _preflight_step(_session(), step, QubitTargets(["0", "1"]), ["0", "1"])
    with pytest.raises(ManualRoundsError, match="qubits 0 and 1 share MUX 0"):
        _check_manual_rounds(_session(), step, ["0", "1"])


@pytest.mark.usefixtures("chip")
def test_reversed_or_unknown_pairs_fail_before_the_run() -> None:
    step = _step("TwoQubit", rounds=[[("5", "4")]])

    with pytest.raises(ManualRoundsError, match=r"5-4 is not a coupling.*4-5 is"):
        _preflight_step(_session(), step, QubitTargets(["4", "5"]), ["4", "5"])


@pytest.mark.usefixtures("chip")
def test_pair_qubits_outside_the_current_qubits_fail() -> None:
    step = _step("TwoQubit", rounds=PAIR_ROUNDS)

    _check_manual_rounds(_session(), step, ["0", "1", "4", "5", "8", "9", "12"])
    # Fewer than two candidates never skips the step silently.
    with pytest.raises(ManualRoundsError, match="qubit 1 of 0-1"):
        _check_manual_rounds(_session(), step, ["0"])


@pytest.mark.parametrize("kind", ["OneQubit", "TwoQubit"])
def test_a_scheduled_step_without_rounds_checks_nothing(kind: str) -> None:
    _preflight_step(_session(), _step(kind), QubitTargets([]), [])
    _check_manual_rounds(_session(), _step(kind), [])


# ---------------------------------------------------------------------------
# Pipeline integration
# ---------------------------------------------------------------------------


def test_target_overrides_never_replace_manual_rounds() -> None:
    spec = _spec([_step("TwoQubit", rounds=PAIR_ROUNDS)])
    for override in (
        FlowTargetOverride(qids=["0", "1"]),
        FlowTargetOverride(coupling_pairs=[["0", "1"]]),
    ):
        with pytest.raises(ValueError, match=r"Target overrides are not accepted.*two_qubit"):
            override_run(QubitTargets(["0"]), spec, override)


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
        "qdash.workflow.service.spec_conversion.resolve_execution_resource_scope",
        scope,
    )
    spec = _spec([_step("OneQubit"), _step("TwoQubit", rounds=PAIR_ROUNDS)])
    mapping = MuxMapping.legacy()
    result = plan_run_resources("chip", QubitTargets(["0"]), spec, mux_mapping=mapping)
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
