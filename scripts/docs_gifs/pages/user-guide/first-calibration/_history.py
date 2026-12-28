"""Delete the calibration history that the demo runs leave behind.

Deleting a chip keeps its history and no API removes it, so this works on the database through
the user-flow-worker container. ``existing_history`` lists what the chip already had before
the macros ran, and ``delete_history`` deletes everything else of that chip.
"""

from __future__ import annotations

import json
from typing import Any

from demo_chip import WORKER_SERVICE, run_in_worker, service_container

# Below the limit the runner sets for the whole cleanup.
DELETE_TIMEOUT_S = 240

LIST_CODE = """
from qdash.dbmodel.calibration_session import CalibrationSessionDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.initialize import initialize
from qdash.dbmodel.qubit_history import QubitHistoryDocument

initialize()
chip = {"project_id": payload["project_id"], "chip_id": payload["chip_id"]}


def values(document, field):
    return document.get_collection().distinct(field, chip)


print(
    json.dumps(
        {
            "executions": values(ExecutionHistoryDocument, "execution_id"),
            "sessions": values(CalibrationSessionDocument, "calibration_session_id"),
            "dates": values(QubitHistoryDocument, "recorded_date"),
        }
    )
)
"""

DELETE_CODE = """
import shutil
import time

from qdash.dbmodel.calibration_session import CalibrationSessionDocument
from qdash.dbmodel.chip_history import ChipHistoryDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.initialize import initialize
from qdash.dbmodel.provenance import (
    ActivityDocument,
    ParameterVersionDocument,
    ProvenanceRelationDocument,
)
from qdash.dbmodel.qubit_history import QubitHistoryDocument
from qdash.dbmodel.run import RunDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.workflow.paths import get_path_resolver

initialize()
project = {"project_id": payload["project_id"]}
chip = {**project, "chip_id": payload["chip_id"]}
keep = payload["keep"]
paths = get_path_resolver()


def delete_files(executions):
    project_id, chip_id = payload["project_id"], payload["chip_id"]
    chip_dir = paths.project_chip_dir(project_id, chip_id)
    # The qubex backend keeps readout classifiers here; the core no longer names the folder.
    classifier_dir = chip_dir / "shared" / "classifier"
    run_dirs = [paths.execution_data_dir(project_id, chip_id, run) for run in executions]
    for run_dir in run_dirs:
        if run_dir.exists():
            shutil.rmtree(run_dir)
    # Drop the folders above that are empty now, deepest first.
    days = sorted({run_dir.parent for run_dir in run_dirs})
    for folder in (*days, chip_dir / "executions", classifier_dir, chip_dir / "shared", chip_dir):
        if folder.exists() and not any(folder.iterdir()):
            folder.rmdir()


def reopen_versions(of_runs):
    # A parameter has one current version per project and qubit, whatever the chip, so a demo
    # run closes the version of another chip. Make that one current again.
    versions = ParameterVersionDocument.get_collection()
    closed_at = {
        (version["parameter_name"], version["qid"], version["valid_from"])
        for version in versions.find(of_runs)
    }
    if not closed_at:
        return
    others = {**project, "execution_id": {"$nin": of_runs["execution_id"]["$in"]}}
    current = {
        (version["parameter_name"], version["qid"])
        for version in versions.find({**others, "valid_until": None})
    }
    times = list({moment for _, _, moment in closed_at})
    for version in list(versions.find({**others, "valid_until": {"$in": times}})):
        key = (version["parameter_name"], version["qid"])
        if key not in current and (*key, version["valid_until"]) in closed_at:
            versions.update_one({"_id": version["_id"]}, {"$set": {"valid_until": None}})


def delete_records(executions):
    of_runs = {**project, "execution_id": {"$in": sorted(executions)}}
    new_sessions = {**chip, "calibration_session_id": {"$nin": keep["sessions"]}}
    new_dates = {**chip, "recorded_date": {"$nin": keep["dates"]}}
    reopen_versions(of_runs)
    # Executions go last: a repeated cleanup finds the other records and files through them.
    return sum(
        document.get_collection().delete_many(query).deleted_count
        for document, query in (
            (ProvenanceRelationDocument, of_runs),
            (ActivityDocument, of_runs),
            (ParameterVersionDocument, of_runs),
            (TaskResultHistoryDocument, of_runs),
            (QubitHistoryDocument, new_dates),
            (ChipHistoryDocument, new_dates),
            (RunDocument, new_sessions),
            (CalibrationSessionDocument, new_sessions),
            (ExecutionHistoryDocument, of_runs),
        )
    )


executions = set()
# A worker of a cancelled run may still write, so repeat until a pass finds nothing.
for _ in range(10):
    executions |= set(
        ExecutionHistoryDocument.get_collection().distinct("execution_id", chip)
    ) - set(keep["executions"])
    delete_files(executions)
    if not delete_records(executions):
        break
    time.sleep(3)
else:
    raise SystemExit("The demo runs still write history; run the cleanup again")
print(f"Deleted the history of {len(executions)} demo runs")
"""


def existing_history(env: dict[str, str], project_id: str, chip_id: str) -> dict[str, Any]:
    """Return the executions, sessions and history dates the chip already has."""
    payload = {"project_id": project_id, "chip_id": chip_id}
    container = service_container(env, WORKER_SERVICE)
    # The last line is the result; the imports may log before it.
    output = run_in_worker(container, LIST_CODE, payload).strip().splitlines()[-1]
    existing: dict[str, Any] = json.loads(output)
    return existing


def delete_history(
    env: dict[str, str], project_id: str, chip_id: str, keep: dict[str, Any]
) -> None:
    """Delete the chip's history and result files, except what ``keep`` lists."""
    payload = {"project_id": project_id, "chip_id": chip_id, "keep": keep}
    container = service_container(env, WORKER_SERVICE)
    output = run_in_worker(container, DELETE_CODE, payload, timeout_s=DELETE_TIMEOUT_S)
    print(output.strip())
