"""Tests for the qubit reads and writes and the lease listing a candidate commit uses."""

from __future__ import annotations

from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.agent_session import AgentBackendApplyLockDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.repository.agent_parameter_state import (
    acquire_backend_apply_lock,
    list_apply_leases,
    read_qubit_data,
    release_backend_apply_lock,
    update_qubit_parameters,
)

PROJECT = "proj-1"


def _qubit() -> None:
    QubitDocument(
        project_id=PROJECT,
        chip_id="chip-1",
        qid="0",
        username="alice",
        data={"rabi": {"value": 1.0}, "untouched": {"value": 7}},
        system_info=SystemInfoModel(),
    ).insert()


def test_read_qubit_data_returns_the_stored_data(init_db: Any) -> None:
    _qubit()

    assert read_qubit_data(PROJECT, "chip-1", "0") == {
        "rabi": {"value": 1.0},
        "untouched": {"value": 7},
    }
    assert read_qubit_data(PROJECT, "chip-1", "9") is None
    assert read_qubit_data("proj-2", "chip-1", "0") is None


def test_update_qubit_parameters_merges_and_returns_the_saved_data(init_db: Any) -> None:
    _qubit()

    data = update_qubit_parameters(
        project_id=PROJECT,
        chip_id="chip-1",
        qid="0",
        parameters={"rabi": {"value": 2.0}},
        username="alice",
    )

    assert data["rabi"]["value"] == 2.0
    assert data["untouched"] == {"value": 7}
    stored = read_qubit_data(PROJECT, "chip-1", "0")
    assert stored is not None
    assert stored["rabi"]["value"] == 2.0


def test_list_apply_leases_reads_every_lease(init_db: Any) -> None:
    assert list_apply_leases() == []
    assert (
        acquire_backend_apply_lock(
            project_id=PROJECT, chip_id="chip-1", session_id="s-1", commit_id="c-1", token="t-1"
        )
        is None
    )

    leases = list_apply_leases()

    assert [(lease["chip_id"], lease["commit_id"]) for lease in leases] == [("chip-1", "c-1")]
    release_backend_apply_lock("chip-1", "c-1", "t-1")
    assert AgentBackendApplyLockDocument.get_collection().count_documents({}) == 0
