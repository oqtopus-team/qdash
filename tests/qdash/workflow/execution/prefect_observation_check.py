"""Run V2 plans in real Prefect flow runs and report the task runs Prefect recorded.

Run it as ``python -m tests.qdash.workflow.execution.prefect_observation_check`` from the
repository root, outside pytest (whose ``tests/conftest.py`` replaces Prefect with a mock).
It starts a temporary Prefect server (``prefect_test_harness``) and runs two flows:

- ``threads``: two driver worker threads run the batches in this process.
- ``dask``: a ``LocalCluster`` of two worker processes runs them.

Each flow runs two one-qubit measurements that overlap in time, then one batch of two
qubits, and a measurement that fails. The script prints one JSON object: per flow, the V2 run summary
and every task run Prefect recorded, read back from its API, with the telemetry its batch
logged. ``test_prefect_observer`` checks that output; run by hand, it shows what the Prefect UI
shows.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

os.environ["ENV"] = "test"
os.environ.pop("PREFECT_API_URL", None)

_FIELD = re.compile(r"(\w+)=(\S+)")
_TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "CRASHED"}


def _plan() -> Any:
    from qdash.workflow.core import TaskCall
    from qdash.workflow.planning import StepPlanInput, plan_from_steps

    from ..core.fakes import FakeBackend
    from ._dask_fakes import REGISTRY

    measured = TaskCall("Measured", call_id="measure", run={"delay": 1.0})
    # time.sleep(-1) raises: the measurement fails on its one qubit.
    broken = TaskCall("Measured", call_id="broken", run={"delay": -1.0})
    steps = [
        StepPlanInput("measure", ("0", "2"), (measured,)),
        # After a barrier both qubits are ready at once: one batch measures them together.
        StepPlanInput(
            "amplitude", ("0", "2"), (TaskCall("CheckAmplitude"),), batch=True, barrier_before=True
        ),
        StepPlanInput("broken", ("3",), (broken,)),
    ]
    return plan_from_steps(steps, REGISTRY, backend=FakeBackend())


def _session(root: Path, remote: Any) -> Any:
    from qdash.repository.calibration_state import CalibrationTarget
    from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
    from qdash.workflow.core import HardwareProfile
    from qdash.workflow.execution.session import ExecutionSession
    from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

    from ..core.fakes import FREQ, FakeBackend
    from ._dask_fakes import REGISTRY, SharedCalibrationStateStore
    from .test_session import CHIP, PROJECT, USER, History, disjoint_device

    store = SharedCalibrationStateStore(str(root / "store.json"))
    for qid in ("0", "1", "2", "3"):
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": 5.0}})
    return ExecutionSession(
        FakeBackend(),
        state_store=store,
        history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), None),
        username=USER,
        chip_id=CHIP,
        calib_dir=str(root),
        task_registry=REGISTRY,
        device=disjoint_device(),
        profile=HardwareProfile("batching", max_batch_size=4),
        max_workers=2,
        session_reuse="safe",
        batch_executor=remote,
    ), store


def _summary(summary: Any) -> dict[str, Any]:
    return {
        **summary.runtime_note(),
        "worker_runs": [
            {"batch_id": r.batch_id, "worker_pid": r.worker_pid, "worker_id": r.worker_id}
            for r in summary.worker_runs
        ],
    }


def _run_flow(name: str, root: Path, remote: Any) -> dict[str, Any]:
    from prefect import flow

    from .test_session import execution

    @flow(name=f"v2-observation-{name}")
    def observed() -> dict[str, Any]:
        running, _ = _session(root, remote)
        return _summary(running.run(_plan(), execution_record=execution()))

    return observed()


def _threads(root: Path) -> dict[str, Any]:
    return _run_flow("threads", root, None)


def _dask(root: Path) -> dict[str, Any]:
    import distributed

    from qdash.workflow.execution.dask_executor import DaskBatchExecutor
    from qdash.workflow.execution.execution_fence import execution_fence_dir

    from ._dask_fakes import FakeWorkerFactory

    cluster = distributed.LocalCluster(
        n_workers=2,
        threads_per_worker=1,
        processes=True,
        scheduler_kwargs={"allowed_failures": 0},
        dashboard_address=":0",
    )
    with (
        cluster,
        distributed.Client(cluster, set_as_default=False) as client,
        execution_fence_dir() as fences,
    ):
        factory = FakeWorkerFactory(str(root / "store.json"), str(root / "log"))
        return _run_flow("dask", root, DaskBatchExecutor(client, factory, fences))


async def _task_runs(flow_name: str) -> list[dict[str, Any]]:
    """The task runs of ``flow_name``'s flow run, once each ended, with their telemetry."""
    from prefect.client.orchestration import get_client
    from prefect.client.schemas.filters import (
        FlowFilter,
        FlowFilterName,
        LogFilter,
        LogFilterTaskRunId,
    )

    async with get_client() as client:
        deadline = time.monotonic() + 30
        while True:
            runs = await client.read_task_runs(
                flow_filter=FlowFilter(name=FlowFilterName(any_=[flow_name]))
            )
            ended = all(r.state_type and r.state_type.value in _TERMINAL for r in runs)
            logs = await client.read_logs(
                log_filter=LogFilter(task_run_id=LogFilterTaskRunId(any_=[r.id for r in runs]))
            )
            reported = {log.task_run_id for log in logs if "Workflow batch" in log.message}
            done = ended and all(r.end_time for r in runs)
            if (done and len(reported) == len(runs)) or time.monotonic() > deadline:
                break
            await asyncio.sleep(0.5)
    found = []
    for run in sorted(runs, key=lambda r: (r.start_time is None, r.start_time)):
        lines = [log.message for log in logs if log.task_run_id == run.id]
        ended_line = next(
            (
                line
                for line in lines
                if re.match(r"Workflow batch (completed|failed|cancelled)", line)
            ),
            "",
        )
        fields = dict(_FIELD.findall(ended_line))
        found.append(
            {
                "task_name": run.task_key.split("-")[0] if run.task_key else None,
                "name": run.name,
                "state": run.state_type.value if run.state_type is not None else None,
                "start_time": run.start_time.isoformat() if run.start_time else None,
                "end_time": run.end_time.isoformat() if run.end_time else None,
                "worker_id": fields.get("worker_id"),
                "worker_pid": fields.get("worker_pid"),
                "active_concurrency": fields.get("active_concurrency"),
                "outcome": fields.get("outcome"),
                "logs": lines,
            }
        )
    return found


def main() -> None:
    from prefect.testing.utilities import prefect_test_harness

    report: dict[str, Any] = {}
    with prefect_test_harness(), tempfile.TemporaryDirectory() as directory:
        for name, run in (("threads", _threads), ("dask", _dask)):
            root = Path(directory) / name
            root.mkdir()
            summary = run(root)
            report[name] = {
                "summary": summary,
                "task_runs": asyncio.run(_task_runs(f"v2-observation-{name}")),
            }
    json.dump(report, sys.stdout)


if __name__ == "__main__":
    main()
