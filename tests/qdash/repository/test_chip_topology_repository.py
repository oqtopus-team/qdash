"""Tests for the repository that stores chips and their empty topology rows."""

from typing import Any

import pytest

from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository.chip_topology import DuplicateChipError, MongoChipTopologyRepository

PROJECT_ID = "project-1"
CHIP_ID = "chip-1"


def _create(repo: MongoChipTopologyRepository, **overrides: Any) -> None:
    fields: dict[str, Any] = {
        "project_id": PROJECT_ID,
        "chip_id": CHIP_ID,
        "username": "alice",
        "size": 2,
        "topology_id": "linear-2",
        "qids": ["0", "1"],
        "coupling_ids": ["0-1", "1-0"],
    }
    repo.create_chip(**(fields | overrides))


def test_create_chip_stores_chip_and_pending_rows(init_db: Any) -> None:
    repo = MongoChipTopologyRepository()

    chip = repo.create_chip(
        project_id=PROJECT_ID,
        chip_id=CHIP_ID,
        username="alice",
        size=2,
        topology_id="linear-2",
        qids=["0", "1"],
        coupling_ids=["0-1", "1-0"],
    )

    assert (chip.chip_id, chip.size, chip.topology_id, chip.activity_status) == (
        CHIP_ID,
        2,
        "linear-2",
        "active",
    )
    assert repo.find_chip(PROJECT_ID, CHIP_ID) == chip
    assert repo.qubit_ids(PROJECT_ID, CHIP_ID) == {"0", "1"}
    assert repo.coupling_ids(PROJECT_ID, CHIP_ID) == {"0-1", "1-0"}
    qubits = QubitDocument.find({"project_id": PROJECT_ID, "chip_id": CHIP_ID}).to_list()
    assert [(q.status, q.username, q.data) for q in qubits] == [("pending", "alice", {})] * 2


def test_create_chip_rejects_a_taken_id_without_writing_rows(init_db: Any) -> None:
    repo = MongoChipTopologyRepository()
    _create(repo)
    QubitDocument.get_collection().delete_many({})
    CouplingDocument.get_collection().delete_many({})

    with pytest.raises(DuplicateChipError):
        _create(repo)

    assert ChipDocument.find({"project_id": PROJECT_ID, "chip_id": CHIP_ID}).count() == 1
    assert repo.qubit_ids(PROJECT_ID, CHIP_ID) == set()
    assert repo.coupling_ids(PROJECT_ID, CHIP_ID) == set()


def test_lookups_are_scoped_to_the_project(init_db: Any) -> None:
    repo = MongoChipTopologyRepository()
    _create(repo)

    assert repo.chip_exists(PROJECT_ID, CHIP_ID)
    assert not repo.chip_exists("project-2", CHIP_ID)
    assert repo.find_chip("project-2", CHIP_ID) is None
    assert repo.qubit_exists(PROJECT_ID, CHIP_ID, "1")
    assert not repo.qubit_exists("project-2", CHIP_ID, "1")
    assert repo.coupling_exists(PROJECT_ID, CHIP_ID, "1-0")
    assert not repo.coupling_exists(PROJECT_ID, CHIP_ID, "0-2")


def test_insert_rows_adds_only_the_given_ids(init_db: Any) -> None:
    repo = MongoChipTopologyRepository()
    _create(repo, qids=["0"], coupling_ids=[])

    assert repo.insert_qubits(project_id=PROJECT_ID, chip_id=CHIP_ID, username="bob", qids=[]) == 0
    assert (
        repo.insert_qubits(project_id=PROJECT_ID, chip_id=CHIP_ID, username="bob", qids=["1"]) == 1
    )
    assert (
        repo.insert_couplings(
            project_id=PROJECT_ID, chip_id=CHIP_ID, username="bob", coupling_ids=["0-1"]
        )
        == 1
    )

    assert repo.qubit_ids(PROJECT_ID, CHIP_ID) == {"0", "1"}
    assert repo.coupling_ids(PROJECT_ID, CHIP_ID) == {"0-1"}
    added = QubitDocument.find_one({"project_id": PROJECT_ID, "qid": "1"}).run()
    assert added is not None
    assert added.username == "bob"
