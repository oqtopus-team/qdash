"""Build the per-call TaskContext that ExecutionRunner hands to one task run."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING

from qdash.common.mux_mapping import canonical_qid
from qdash.datamodel.task import CalibDataModel
from qdash.workflow.engine.task.context import TaskContext

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.engine.config import CalibConfig
    from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
    from qdash.workflow.engine.task.snapshot_loader import SnapshotParameterLoader


def relevant_qubit_ids(qid: str) -> list[str]:
    """Return the qubits a run on ``qid`` reads: the qubit itself, or a coupling's pair."""
    if "-" in qid:
        return qid.split("-")
    return [qid]


def scoped_calib_data(session_data: CalibDataModel, qids: list[str]) -> CalibDataModel:
    """Copy the session calibration data that a run on ``qids`` may read."""
    relevant = list(dict.fromkeys(q for qid in qids for q in relevant_qubit_ids(qid)))
    return CalibDataModel(
        qubit={q: deepcopy(session_data.qubit[q]) for q in relevant if q in session_data.qubit},
        coupling={
            q: deepcopy(session_data.coupling[q]) for q in qids if q in session_data.coupling
        },
    )


def build_execution_context(
    config: CalibConfig,
    session_context: TaskContext,
    qids: list[str],
    upstream_id: str | None,
    *,
    history_recorder: TaskHistoryRecorder,
    snapshot_loader: SnapshotParameterLoader | None,
    source_task_id: str | None,
    update_calibration_parameters: bool,
    last_task_id_by_qid: Mapping[str, str],
) -> TaskContext:
    """Create a fresh TaskContext for one call on ``qids``.

    It carries a copy of the session calibration data the call may read and chains each
    run to ``upstream_id``, or else to the qid's own previous run in
    ``last_task_id_by_qid``.
    """
    exec_context = TaskContext(
        username=config.username,
        execution_id=config.execution_id,
        qids=qids,
        calib_dir=session_context.calib_dir,
        history_recorder=history_recorder,
        snapshot_loader=snapshot_loader,
        source_task_id=source_task_id,
        force_update_params=config.force_update_params,
        update_calibration_parameters=update_calibration_parameters,
        mux_mapping=config.mux_mapping,
    )
    exec_context.state.calib_data = scoped_calib_data(session_context.calib_data, qids)

    if upstream_id is not None:
        exec_context.set_upstream_task_id(upstream_id)
    else:
        # Every qubit or coupling run, including MUX-distributed siblings that
        # are not in ``qids``, chains to its own previous run. Global and
        # system tasks have no per-qid identity and keep the first target's.
        last_ids = [last_task_id_by_qid.get(canonical_qid(qid), "") for qid in qids]
        exec_context.set_upstream_task_ids_by_qid(
            last_task_id_by_qid,
            fallback_task_id=next((task_id for task_id in last_ids if task_id), ""),
        )
    return exec_context
