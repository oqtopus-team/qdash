"""``GenerateCRSchedule`` plans pairs with the backend's planner and groups them with its
two-qubit scheduler plugin; the directed pairs of CouplingTargets run exactly as listed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.calibration_spec import CalibrationSpecTargets
from qdash.plugin_sdk import TargetPlan
from qdash.workflow.planning import pair_planning
from qdash.workflow.service.barriers import GenerateCRSchedule, StepContext

if TYPE_CHECKING:
    from qdash.workflow.service.runtime import CalibrationRuntime

PAIRS = [("0", "1"), ("1", "0"), ("4", "5")]
QUBITS = ["0", "1", "4", "5"]
CHIP_COUPLINGS = {"0-1", "1-0", "4-5", "5-4", "8-9", "9-8"}


@pytest.fixture
def planned(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The planner requests, answered with the couplings ``0-1``, ``4-5`` and ``8-9``; the
    chip's couplings are :data:`CHIP_COUPLINGS` and its backend describes no wiring."""
    requests: list[dict[str, Any]] = []

    def plan_pairs(**kwargs: Any) -> TargetPlan:
        requests.append(kwargs)
        return TargetPlan(selected_targets=("0-1", "4-5", "8-9"))

    monkeypatch.setattr(pair_planning, "plan_pairs", plan_pairs)
    monkeypatch.setattr(
        "qdash.workflow.service.round_checks.chip_coupling_ids",
        lambda project_id, chip_id: set(CHIP_COUPLINGS),
    )
    monkeypatch.setattr(
        "qdash.workflow.planning.wiring.load_backend_wiring_ir",
        lambda chip_id, backend_name=None: None,
    )
    logger = SimpleNamespace(info=lambda *_: None, warning=lambda *_: None)
    monkeypatch.setattr(
        "qdash.workflow.service.barriers.cr_schedule.get_run_logger", lambda: logger
    )
    return requests


def _session() -> CalibrationRuntime:
    session = SimpleNamespace(
        chip_id="chip",
        backend_name="fake",
        username="alice",
        project_id="project",
        mux_mapping=MuxMapping.legacy(),
    )
    return cast("CalibrationRuntime", session)


def _pairs(groups: list[list[tuple[str, str]]]) -> list[tuple[str, str]]:
    return [pair for group in groups for pair in group]


def _shares_a_qubit(group: list[tuple[str, str]]) -> bool:
    qubits = [qid for pair in group for qid in pair]
    return len(qubits) != len(set(qubits))


def test_target_pairs_run_in_their_direction_without_extra_pairs(
    planned: list[dict[str, Any]],
) -> None:
    ctx = GenerateCRSchedule(max_parallel_ops=4).execute(
        _session(), CalibrationSpecTargets(pairs=PAIRS), StepContext(candidate_qids=QUBITS)
    )

    groups = ctx.metadata["cr_schedule"]
    # Exactly the listed pairs, never generated from qubits, and none reversed.
    assert planned == []
    assert sorted(_pairs(groups)) == sorted(PAIRS)
    assert not any(_shares_a_qubit(group) for group in groups)
    assert sorted(ctx.candidate_couplings) == ["0-1", "1-0", "4-5"]


def test_pairs_of_filtered_qubits_are_left_out(planned: list[dict[str, Any]]) -> None:
    ctx = StepContext(candidate_qids=["0", "1", "4"])  # A filter removed qubit 5.

    GenerateCRSchedule().execute(_session(), CalibrationSpecTargets(pairs=PAIRS), ctx)

    assert sorted(_pairs(ctx.metadata["cr_schedule"])) == [("0", "1"), ("1", "0")]


def test_a_listed_pair_the_chip_does_not_couple_is_refused(
    planned: list[dict[str, Any]],
) -> None:
    with pytest.raises(ValueError, match=r"not found on chip chip: \['0-4'\]"):
        GenerateCRSchedule().execute(
            _session(),
            CalibrationSpecTargets(pairs=[("0", "1"), ("0", "4")]),
            StepContext(candidate_qids=QUBITS),
        )


def test_inverse_is_rejected_for_coupling_targets(planned: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError, match="inverse does not apply to CouplingTargets"):
        GenerateCRSchedule(inverse=True).execute(
            _session(), CalibrationSpecTargets(pairs=PAIRS), StepContext(candidate_qids=QUBITS)
        )
    assert planned == []


def test_qubit_targets_plan_pairs_among_the_candidates(planned: list[dict[str, Any]]) -> None:
    qubits = [*QUBITS, "8", "9"]

    ctx = GenerateCRSchedule(inverse=True).execute(
        _session(), CalibrationSpecTargets(qids=qubits), StepContext(candidate_qids=qubits)
    )

    [request] = planned
    assert request["candidates"] == qubits
    assert request["inverse"] is True
    assert request["backend_name"] == "fake"
    assert sorted(_pairs(ctx.metadata["cr_schedule"])) == [("0", "1"), ("4", "5"), ("8", "9")]
    assert ctx.candidate_couplings is not None
    assert sorted(ctx.candidate_couplings) == ["0-1", "4-5", "8-9"]


def test_max_parallel_ops_caps_every_group(planned: list[dict[str, Any]]) -> None:
    qubits = [*QUBITS, "8", "9"]

    ctx = GenerateCRSchedule(max_parallel_ops=1).execute(
        _session(), CalibrationSpecTargets(qids=qubits), StepContext(candidate_qids=qubits)
    )

    groups = ctx.metadata["cr_schedule"]
    assert [len(group) for group in groups] == [1, 1, 1]
    assert sorted(_pairs(groups)) == [("0", "1"), ("4", "5"), ("8", "9")]


def test_empty_generation_replaces_an_older_schedule(planned: list[dict[str, Any]]) -> None:
    ctx = StepContext(candidate_qids=["0", "4"])
    ctx.metadata["cr_schedule"] = [[("0", "1")]]

    GenerateCRSchedule().execute(_session(), CalibrationSpecTargets(pairs=PAIRS), ctx)

    assert ctx.metadata["cr_schedule"] == []
    assert ctx.candidate_couplings == []
