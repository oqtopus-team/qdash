"""MongoDB persistence of a chip's skeleton: the chip row and its empty topology rows.

A new chip is stored with one ``pending`` qubit row per topology qubit and one ``pending``
coupling row per directed topology edge. The rows carry no calibration data until a task
writes some; existing rows are never overwritten here.
"""

from collections.abc import Iterable

from pymongo.errors import DuplicateKeyError

from qdash.datamodel.chip import ChipModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository.lookups import user_id_for_username


class DuplicateChipError(Exception):
    """The project already stores a chip with this ID (its unique index rejected the write)."""


def _chip_model(doc: ChipDocument) -> ChipModel:
    return ChipModel(
        project_id=doc.project_id,
        chip_id=doc.chip_id,
        username=doc.username,
        size=doc.size,
        topology_id=doc.topology_id,
        activity_status=doc.activity_status,
        installed_at=doc.installed_at,
        system_info=doc.system_info,
    )


class MongoChipTopologyRepository:
    """Creates chips and the empty qubit and coupling rows of their topology."""

    def chip_exists(self, project_id: str | None, chip_id: str) -> bool:
        """Whether the project stores a chip with this ID."""
        return ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).exists()

    def find_chip(self, project_id: str, chip_id: str) -> ChipModel | None:
        """The chip with this ID in the project, or None."""
        doc = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        return None if doc is None else _chip_model(doc)

    def create_chip(
        self,
        *,
        project_id: str | None,
        chip_id: str,
        username: str,
        size: int,
        topology_id: str,
        qids: Iterable[str],
        coupling_ids: Iterable[str],
    ) -> ChipModel:
        """Store a chip, then its qubit and coupling rows in one bulk write each.

        Raises ``DuplicateChipError`` when the chip ID is already taken in the project; no
        qubit or coupling row is written then.
        """
        user_id = user_id_for_username(username)
        chip = ChipDocument(
            project_id=project_id,
            user_id=user_id,
            username=username,
            chip_id=chip_id,
            size=size,
            topology_id=topology_id,
            system_info={},
        )
        try:
            chip.save()
        except DuplicateKeyError as exc:
            raise DuplicateChipError(chip_id) from exc
        self._insert_qubits(project_id, chip_id, username, user_id, qids)
        self._insert_couplings(project_id, chip_id, username, user_id, coupling_ids)
        return _chip_model(chip)

    def qubit_ids(self, project_id: str, chip_id: str) -> set[str]:
        """The ``qid`` of every stored qubit row of the chip, read without calibration data."""
        rows = QubitDocument.get_collection().find(
            {"project_id": project_id, "chip_id": chip_id}, {"_id": 0, "qid": 1}
        )
        return {row["qid"] for row in rows}

    def coupling_ids(self, project_id: str, chip_id: str) -> set[str]:
        """The ``qid`` of every stored coupling row of the chip, read without calibration data."""
        rows = CouplingDocument.get_collection().find(
            {"project_id": project_id, "chip_id": chip_id}, {"_id": 0, "qid": 1}
        )
        return {row["qid"] for row in rows}

    def qubit_exists(self, project_id: str, chip_id: str, qid: str) -> bool:
        """Whether the chip stores a qubit row with this ``qid``."""
        query = {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        return QubitDocument.find_one(query).exists()

    def coupling_exists(self, project_id: str, chip_id: str, coupling_id: str) -> bool:
        """Whether the chip stores a coupling row with this ``qid``."""
        query = {"project_id": project_id, "chip_id": chip_id, "qid": coupling_id}
        return CouplingDocument.find_one(query).exists()

    def insert_qubits(
        self, *, project_id: str, chip_id: str, username: str, qids: Iterable[str]
    ) -> int:
        """Store an empty ``pending`` row per qubit in one bulk write; return how many."""
        ids = list(qids)
        if not ids:
            return 0
        user_id = user_id_for_username(username)
        return self._insert_qubits(project_id, chip_id, username, user_id, ids)

    def insert_couplings(
        self, *, project_id: str, chip_id: str, username: str, coupling_ids: Iterable[str]
    ) -> int:
        """Store an empty ``pending`` row per coupling in one bulk write; return how many."""
        ids = list(coupling_ids)
        if not ids:
            return 0
        user_id = user_id_for_username(username)
        return self._insert_couplings(project_id, chip_id, username, user_id, ids)

    @staticmethod
    def _insert_qubits(
        project_id: str | None,
        chip_id: str,
        username: str,
        user_id: str | None,
        qids: Iterable[str],
    ) -> int:
        documents = [
            QubitDocument(
                project_id=project_id,
                user_id=user_id,
                username=username,
                chip_id=chip_id,
                qid=qid,
                status="pending",
                data={},
                system_info={},
            )
            for qid in qids
        ]
        if documents:
            QubitDocument.insert_many(documents)
        return len(documents)

    @staticmethod
    def _insert_couplings(
        project_id: str | None,
        chip_id: str,
        username: str,
        user_id: str | None,
        coupling_ids: Iterable[str],
    ) -> int:
        documents = [
            CouplingDocument(
                project_id=project_id,
                user_id=user_id,
                username=username,
                qid=coupling_id,
                status="pending",
                chip_id=chip_id,
                data={},
                system_info={},
            )
            for coupling_id in coupling_ids
        ]
        if documents:
            CouplingDocument.insert_many(documents)
        return len(documents)
