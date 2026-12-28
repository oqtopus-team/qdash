"""MongoDB persistence of chip edits: metadata and chip deletion.

Deleting a chip removes its qubit and coupling rows, detaches it from cool-downs, and keeps the
history collections and task results for audit.
"""

from dataclasses import dataclass
from typing import Literal

from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.cooldown import CooldownDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument


@dataclass(frozen=True)
class ChipEntityCounts:
    """How many qubit and coupling rows a chip stores."""

    qubits: int
    couplings: int


@dataclass(frozen=True)
class ChipDeletionCounts(ChipEntityCounts):
    """The rows that reference a chip, counted before it is deleted."""

    task_results: int
    qubit_history_snapshots: int
    coupling_history_snapshots: int
    cooldowns_referencing: int


class MongoChipAdminRepository:
    """Edits a chip's metadata, and deletes chips."""

    @staticmethod
    def _find(project_id: str, chip_id: str) -> ChipDocument | None:
        return ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()

    def exists(self, project_id: str, chip_id: str) -> bool:
        """Whether the project has the chip."""
        return ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).exists()

    def update_chip(
        self,
        project_id: str,
        chip_id: str,
        *,
        topology_id: str | None = None,
        activity_status: Literal["active", "inactive"] | None = None,
    ) -> bool:
        """Set the given fields and the update time; False when the chip does not exist.

        A field left as None keeps its stored value.
        """
        doc = self._find(project_id, chip_id)
        if doc is None:
            return False
        if topology_id is not None:
            doc.topology_id = topology_id
        if activity_status is not None:
            doc.activity_status = activity_status
        doc.system_info.update_time()
        doc.save()
        return True

    def count_entities(self, project_id: str, chip_id: str) -> ChipEntityCounts:
        """How many qubit and coupling rows the chip stores."""
        scope = {"project_id": project_id, "chip_id": chip_id}
        return ChipEntityCounts(
            qubits=QubitDocument.find(scope).count(),
            couplings=CouplingDocument.find(scope).count(),
        )

    def count_deletion_impact(self, project_id: str, chip_id: str) -> ChipDeletionCounts:
        """The rows that reference the chip: entities, results, history and cool-downs."""
        scope = {"project_id": project_id, "chip_id": chip_id}
        return ChipDeletionCounts(
            qubits=QubitDocument.find(scope).count(),
            couplings=CouplingDocument.find(scope).count(),
            task_results=TaskResultHistoryDocument.find(scope).count(),
            qubit_history_snapshots=QubitHistoryDocument.find(scope).count(),
            coupling_history_snapshots=CouplingHistoryDocument.find(scope).count(),
            cooldowns_referencing=CooldownDocument.find(
                {"project_id": project_id, "chip_ids": chip_id}
            ).count(),
        )

    def delete_chip(self, project_id: str, chip_id: str) -> None:
        """Delete the chip with its qubit and coupling rows, and detach it from cool-downs.

        History snapshots and task results are kept for audit.
        """
        scope = {"project_id": project_id, "chip_id": chip_id}
        QubitDocument.get_collection().delete_many(scope)
        CouplingDocument.get_collection().delete_many(scope)
        CooldownDocument.get_collection().update_many(
            {"project_id": project_id, "chip_ids": chip_id},
            {"$pull": {"chip_ids": chip_id}},
        )
        ChipDocument.get_collection().delete_one(scope)
