"""Durable progress of an evaluation run: lease heartbeat, counts, and stale-work recovery."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta

from qdash.common.utils.datetime import ensure_timezone, now
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.evaluation_run import EvaluationRunDocument

STALE_AFTER = timedelta(
    seconds=max(60, int(os.environ.get("EVALUATION_STALE_AFTER_SECONDS", "1800")))
)
HEARTBEAT_SECONDS = max(5, int(os.environ.get("EVALUATION_HEARTBEAT_SECONDS", "30")))


def find_run(run_id: str) -> EvaluationRunDocument | None:
    """The run with this ID, in any project."""
    run = EvaluationRunDocument.find_one(EvaluationRunDocument.run_id == run_id).run()
    return run if isinstance(run, EvaluationRunDocument) else None


async def heartbeat(run_id: str) -> None:
    """Keep a durable lease fresh while this process owns a run."""
    while True:
        run = find_run(run_id)
        if run is None or run.status != "running":
            return
        run.heartbeat_at = now()
        run.save()
        await asyncio.sleep(HEARTBEAT_SECONDS)


def fail(doc: EvaluationDocument, error: str) -> None:
    """Close one evaluation as failed with a bounded error message."""
    doc.status = "failed"
    doc.error = error[:2000]
    doc.completed_at = now()
    doc.save()


def refresh_run(run_id: str) -> None:
    """Recompute a run's progress from its evaluations."""
    run = find_run(run_id)
    if run is None:
        return
    evaluations = EvaluationDocument.find(EvaluationDocument.run_id == run_id).to_list()
    run.total = len(evaluations)
    run.completed_count = sum(1 for doc in evaluations if doc.status == "completed")
    run.failed_count = sum(1 for doc in evaluations if doc.status == "failed")
    first = next((doc for doc in evaluations if doc.status == "completed"), None)
    if first is not None:
        run.model = run.model or (first.output.model if first.output else None)
        run.evaluator = run.evaluator or first.evaluator
    unfinished = any(doc.status in {"pending", "running"} for doc in evaluations)
    if not unfinished and run.status == "running":
        run.status = "completed"
        run.completed_at = now()
    run.save()


def reconcile_run(run: EvaluationRunDocument, *, owned: bool) -> bool:
    """Close unfinished work that no process can own after its lease expires.

    `owned` is whether this process still runs the run in the background. Returns
    whether the stored run changed.
    """
    if run.status != "running" or owned:
        return False
    cutoff = now() - STALE_AFTER
    heartbeat_at = ensure_timezone(run.heartbeat_at or run.requested_at)
    if heartbeat_at is not None and heartbeat_at > cutoff:
        return False
    unfinished = EvaluationDocument.find(
        {"run_id": run.run_id, "status": {"$in": ["pending", "running"]}}
    ).to_list()
    if not unfinished:
        refresh_run(run.run_id)
        return True
    completed_at = now()
    for doc in unfinished:
        doc.status = "interrupted"
        doc.error = "evaluation worker stopped before completion; retry the run"
        doc.completed_at = completed_at
        doc.save()
    refresh_run(run.run_id)
    refreshed = find_run(run.run_id)
    if refreshed is not None:
        refreshed.status = "interrupted"
        refreshed.save()
    return True
