"""Gate coherence limit calculation template.

Calculates theoretical fidelity limit of 1Q and 2Q gates
from T1, T2 coherence times and gate duration.

Example:
    coherence_limit(
        username="alice",
        chip_id="64Qv3",
        mux_ids=[0, 1, 2, 3],
    )

    coherence_limit(
        username="alice",
        chip_id="64Qv3",
        qids=["0", "1", "2", "3"],
    )
"""

from typing import Any

from qdash.calibration import (
    CalibrationTargets,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
    TwoQubit,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context


@calibration_flow(session_name="Gate Coherence Limit")
def coherence_limit(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    scheduling_policy: str = "mux_first",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Gate coherence limit calculation flow.

    Calculates the theoretical fidelity limit from coherence times (T1, T2)
    and gate duration for both 1Q and 2Q gates.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate (uses MUX-based scheduling)
        exclude_qids: Qubit IDs to exclude (only with mux_ids)
        qids: Qubit IDs to calibrate (fallback if mux_ids not set)
        scheduling_policy: Order of the ready work (default: "mux_first"):
            - "mux_first": MUXes run in parallel, and when workers are short the ones
              already started finish before new ones start
            - "wavefront": each qubit goes on as soon as its data and hardware are free
            - "round": every qubit finishes a task before any starts the next one
            - "serial": one task on one qubit at a time
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results
    """
    # =========================================================================
    # Configuration
    # =========================================================================

    if exclude_qids is None:
        exclude_qids = []

    targets: CalibrationTargets
    if mux_ids is not None:
        targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)
    elif qids is not None:
        targets = QubitTargets(qids=qids)
    else:
        raise ValueError("mux_ids or qids is required; select targets before running this flow")

    steps = [
        # 1Q coherence limit
        OneQubit(
            step_id="coherence_limit_1q",
            tasks=[TaskCall(name="Check1QGateCoherenceLimit", run={"drag_hpi_duration": 16})],
            scheduling_policy=scheduling_policy,
        ),
        # 2Q coherence limit on the CR pairs qubex-cr selects
        TwoQubit(
            step_id="coherence_limit_2q",
            tasks=[TaskCall(name="Check2QGateCoherenceLimit")],
            target_planner="qubex-cr",
        ),
    ]

    # =========================================================================
    # Execution
    # =========================================================================

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=steps,
        tags=tags,
    )
