"""Every Qubex flow template lowers and validates on Workflow Core V2 with the real tasks.

Each template builds its steps as a launch does; they are converted into the calibration
spec ``CalibrationSession.run`` runs, planned on a 16-qubit chip and lowered against the
Qubex backend's own task registry, and every segment's plan passes the checks a run makes
before anything reaches the hardware. Calibration publication stays on: a coupling task
publishes every output on its coupling, where V1's ``ResultSaver`` stores it.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

import pytest

from qdash.plugin_sdk import TaskTypes, TopologyView
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.engine.v2_bridge import validate_plan
from qdash.workflow.engine.v2_graph import (
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash.workflow.service._internal.definitions import runtime_target, validated_steps
from qdash.workflow.service._internal.execution.v2_service_runner import spec_of_steps
from qdash.workflow.v2 import TargetId
from qdash_qubex.backend import QubexBackend
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)

if TYPE_CHECKING:
    from qdash.workflow.v2 import TaskRun

QUBITS = [str(qid) for qid in range(16)]
MUXES = [0, 1, 2, 3]


def _lattice() -> TopologyView:
    """A 4x4 lattice, each coupling in both directions."""
    edges = []
    for qid in range(16):
        row, col = divmod(qid, 4)
        if col < 3:
            edges.append((str(qid), str(qid + 1)))
        if row < 3:
            edges.append((str(qid), str(qid + 4)))
    return TopologyView(
        qubits=tuple(QUBITS),
        couplings=tuple(pair for a, b in edges for pair in ((a, b), (b, a))),
    )


def _planning() -> PlanningContext:
    # No two lattice neighbours share a frequency, so every coupling has a direction.
    state = {
        qid: {
            "qubit_frequency": {"value": 7.0 + (int(qid) * 37 % 11) / 10, "unit": "GHz"},
            "x90_gate_fidelity": {"value": 0.99, "unit": ""},
        }
        for qid in QUBITS
    }
    return PlanningContext(
        chip_id="chip",
        candidate_qids=frozenset(QUBITS),
        topology=_lattice(),
        qid_to_mux={qid: int(qid) // 4 for qid in QUBITS},
        calibration_state=state,
        backend=QubexBackend,
    )


TEMPLATES: list[tuple[str, dict[str, Any]]] = [
    ("one_qubit", {"mux_ids": MUXES}),
    ("one_qubit", {"mux_ids": MUXES, "batch": True}),
    ("full_calibration", {"mux_ids": MUXES}),
    ("fast_full_calibration", {"mux_ids": MUXES}),
    ("two_qubit", {"qids": QUBITS}),
    ("two_qubit", {"qids": QUBITS, "inverse": True}),
    ("characterization", {"mux_ids": MUXES}),
    ("coherence_limit", {"mux_ids": MUXES}),
]


def _lowered(monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]) -> list[TaskRun]:
    """The ops of every calibration segment of template ``name``, each validated."""
    module = importlib.import_module(f"qdash_qubex.templates.{name}")
    install_fake_session(monkeypatch, module, fake_session_class())
    result = getattr(module, name)(username="alice", chip_id="chip", **kwargs)
    spec = spec_of_steps(
        runtime_target(result["definition_targets"]), validated_steps(result["definitions"])
    )
    registry = dict(backend_tasks("qubex"))
    segments = lower_calibration_spec(
        spec,
        step_targets={},
        task_registry=registry,
        backend=QubexBackend({}),
        planning=_planning(),
    )
    ops: list[TaskRun] = []
    for segment in segments:
        if isinstance(segment, CalibrationSegment):
            validate_plan(segment.plan, registry)
            ops.extend(op for op in segment.plan.ops if not op.is_barrier)
    return ops


def _case_id(name: str, kwargs: dict[str, Any]) -> str:
    options = sorted(set(kwargs) - {"mux_ids", "qids"})
    return "-".join([name, *options])


@pytest.mark.parametrize(
    ("name", "kwargs"), TEMPLATES, ids=[_case_id(name, kw) for name, kw in TEMPLATES]
)
def test_the_template_lowers_and_validates_with_the_qubex_tasks(
    monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]
) -> None:
    ops = _lowered(monkeypatch, name, kwargs)

    assert ops
    registry = dict(backend_tasks("qubex"))
    couplings = [op for op in ops if registry[op.task_name].task_type == TaskTypes.COUPLING]
    for op in couplings:
        # Every coupling task publishes, and only on its own coupling.
        [site] = op.sites
        assert TargetId(site).kind == "coupling"
        assert {key_site for key_site, _ in op.writes} <= {site}
    if name in ("full_calibration", "fast_full_calibration", "two_qubit"):
        published = {op.task_name for op in couplings if op.update_params and op.writes}
        assert {"CheckCrossResonance", "CreateZX90"} <= published


def test_the_cross_resonance_outputs_are_stored_on_the_coupling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ops = _lowered(monkeypatch, "two_qubit", {"qids": QUBITS})

    cross_resonance = next(op for op in ops if op.task_name == "CheckCrossResonance")
    [site] = cross_resonance.sites
    names = {name for _, name in cross_resonance.writes}
    # Outputs declared with qid_role "control" or "target" too.
    assert {"cr_amplitude", "cancel_amplitude", "cr_duration"} <= names
    assert {key_site for key_site, _ in cross_resonance.writes} == {site}
