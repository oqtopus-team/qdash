"""Reads and conditional writes of runs as the API's run ledger launches them.

The ledger records a run before it creates the flow run, then admits, settles, or retries the
attempt that holds it (see ``qdash.api.services.run_ledger``). Every write here is one insert
or one conditional update of one run, keyed by the attempt's dispatch token, so an attempt
overtaken by another changes nothing. The worker's side of the ledger is
``qdash.repository.run_ledger``.
"""

from __future__ import annotations

from typing import Any, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.run import RunAdmission, RunDispatchStatus
from qdash.dbmodel.calibration.run import RUN_DISPATCH_STALE_AFTER, RunDocument
from qdash.repository.run_ledger import insert_run

# The stored run this repository returns and accepts. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
RunRecord: TypeAlias = RunDocument


class RunAlreadyRecorded(RuntimeError):
    """Another run already holds this run's ID or idempotency scope; nothing was recorded."""


def record_run(doc: RunDocument) -> None:
    """Insert a new run.

    Raises :class:`RunAlreadyRecorded` when another run holds its ID or scope, and
    ``RunScopeIndexConflict`` when the earlier run-scope index refuses a run without a
    calibration session.
    """
    try:
        insert_run(doc)
    except DuplicateKeyError as exc:
        raise RunAlreadyRecorded(f"Run {doc.run_id} or its scope is already recorded") from exc


def find_run(project_id: str, run_id: str) -> RunDocument | None:
    """The project's run with this ID, or None."""
    return RunDocument.find_one({"project_id": project_id, "run_id": run_id}).run()


def find_run_by_scope(project_id: str, idempotency_scope: str) -> RunDocument | None:
    """The project's run recorded under an idempotency scope, or None."""
    return RunDocument.find_one(
        {"project_id": project_id, "idempotency_scope": idempotency_scope}
    ).run()


def find_legacy_run(
    project_id: str, calibration_session_id: str, idempotency_key: str
) -> RunDocument | None:
    """A run recorded before scopes existed, by its session and key, or None."""
    return RunDocument.find_one(
        {
            "project_id": project_id,
            "calibration_session_id": calibration_session_id,
            "idempotency_key": idempotency_key,
            "idempotency_scope": None,
        }
    ).run()


def retry_rejected(run_id: str, dispatch_token: str, fields: dict[str, Any]) -> bool:
    """Start a new attempt of a run QDash refused, setting ``fields`` and counting it.

    Only while the run is still ``rejected`` by the attempt holding ``dispatch_token``; False
    when another request started an attempt first.
    """
    result = RunDocument.get_collection().update_one(
        {
            "run_id": run_id,
            "status": RunDispatchStatus.REJECTED.value,
            "dispatch_token": dispatch_token,
        },
        {"$set": fields, "$inc": {"attempts": 1}},
    )
    return int(result.matched_count) == 1


def admit(run_id: str, dispatch_token: str) -> bool:
    """Record a dispatching attempt's admission; False when it no longer holds the run."""
    result = RunDocument.get_collection().update_one(
        {
            "run_id": run_id,
            "dispatch_token": dispatch_token,
            "status": RunDispatchStatus.DISPATCHING.value,
            "admission": RunAdmission.PENDING.value,
        },
        {"$set": {"admission": RunAdmission.ADMITTED.value, "updated_at": now()}},
    )
    return int(result.matched_count) == 1


def settle(
    run_id: str, dispatch_token: str, outcome: RunDispatchStatus, fields: dict[str, Any]
) -> bool:
    """Record a launch's outcome, only for the dispatching attempt holding the run.

    A launch reporting another flow run (``fields["flow_run_id"]``) than the one already bound
    to the run never replaces the binding: the run is recorded ``unknown`` instead. Returns
    whether that conflict was recorded.
    """
    held = {
        "run_id": run_id,
        "dispatch_token": dispatch_token,
        "status": RunDispatchStatus.DISPATCHING.value,
    }
    collection = RunDocument.get_collection()
    flow_run_id = fields.get("flow_run_id")
    if not flow_run_id:
        collection.update_one(
            held, {"$set": {"status": outcome.value, "updated_at": now(), **fields}}
        )
        return False
    result = collection.update_one(
        {**held, "flow_run_id": {"$in": [None, flow_run_id]}},
        {"$set": {"status": outcome.value, "updated_at": now(), **fields}},
    )
    if result.matched_count:
        return False
    conflict = collection.update_one(
        held,
        {
            "$set": {
                "status": RunDispatchStatus.UNKNOWN.value,
                "updated_at": now(),
                "error": (
                    f"The launch reported flow run {flow_run_id}, but another "
                    "flow run had already claimed this run"
                ),
            }
        },
    )
    return bool(conflict.matched_count)


__all__ = [
    "RUN_DISPATCH_STALE_AFTER",
    "RunAlreadyRecorded",
    "RunRecord",
    "admit",
    "find_legacy_run",
    "find_run",
    "find_run_by_scope",
    "record_run",
    "retry_rejected",
    "settle",
]
