"""Tests for the chip initializer's bulk writes and projected reads."""

from typing import Any

import pytest

from qdash.api.services.chip.initializer import ChipInitializer
from qdash.common.config.topology import load_topology
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.odm import Document

TOPOLOGY_ID = "linear-16"
PROJECT_ID = "chip-project"


@pytest.fixture
def no_single_inserts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any one-row insert, so the rows must be written in bulk."""

    def refuse(self: Document) -> Document:
        raise AssertionError(f"unexpected single insert of {type(self).__name__}")

    monkeypatch.setattr(Document, "insert", refuse)


def _expected() -> tuple[set[str], set[str]]:
    topology = load_topology(TOPOLOGY_ID)
    qubits = {str(qid) for qid in topology.qubits}
    couplings = {f"{a}-{b}" for a, b in ChipInitializer._bi_direction(topology.couplings)}
    return qubits, couplings


def _stored(document: type[QubitDocument] | type[CouplingDocument]) -> list[Any]:
    return document.find({"project_id": PROJECT_ID, "chip_id": "chip-1"}).to_list()


def test_create_chip_writes_every_topology_row_in_bulk(
    init_db: Any, no_single_inserts: None
) -> None:
    size = load_topology(TOPOLOGY_ID).num_qubits

    ChipInitializer.create_chip(
        username="alice",
        chip_id="chip-1",
        size=size,
        project_id=PROJECT_ID,
        topology_id=TOPOLOGY_ID,
    )

    qubits, couplings = _expected()
    stored_qubits = _stored(QubitDocument)
    assert {doc.qid for doc in stored_qubits} == qubits
    assert {doc.qid for doc in _stored(CouplingDocument)} == couplings
    assert all(doc.id is not None and doc.status == "pending" for doc in stored_qubits)


def test_ensure_topology_documents_adds_only_missing_rows(
    init_db: Any, no_single_inserts: None
) -> None:
    size = load_topology(TOPOLOGY_ID).num_qubits
    ChipInitializer.create_chip(
        username="alice",
        chip_id="chip-1",
        size=size,
        project_id=PROJECT_ID,
        topology_id=TOPOLOGY_ID,
    )
    QubitDocument.find_one({"project_id": PROJECT_ID, "chip_id": "chip-1", "qid": "0"}).update(
        {"$set": {"data": {"t1": {"value": 42}}}}
    ).run()
    QubitDocument.find_one(
        {"project_id": PROJECT_ID, "chip_id": "chip-1", "qid": "1"}
    ).delete().run()
    CouplingDocument.find_one(
        {"project_id": PROJECT_ID, "chip_id": "chip-1", "qid": "0-1"}
    ).delete().run()

    created = ChipInitializer.ensure_topology_documents(
        project_id=PROJECT_ID, chip_id="chip-1", topology_id=TOPOLOGY_ID, size=size
    )

    assert created == (1, 1)
    qubits, couplings = _expected()
    assert sorted(doc.qid for doc in _stored(QubitDocument)) == sorted(qubits)
    assert sorted(doc.qid for doc in _stored(CouplingDocument)) == sorted(couplings)
    kept = QubitDocument.find_one({"project_id": PROJECT_ID, "chip_id": "chip-1", "qid": "0"}).run()
    assert kept is not None
    assert kept.data == {"t1": {"value": 42}}

    assert ChipInitializer.ensure_topology_documents(
        project_id=PROJECT_ID, chip_id="chip-1", topology_id=TOPOLOGY_ID, size=size
    ) == (0, 0)
