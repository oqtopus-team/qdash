"""Chip initialization service for API layer."""

import logging
from typing import ClassVar

from qdash.common.config.topology import TopologyDefinition, load_topology
from qdash.datamodel.chip import ChipModel
from qdash.repository.chip_topology import DuplicateChipError, MongoChipTopologyRepository

logger = logging.getLogger(__name__)


class ChipAlreadyExistsError(ValueError):
    """A chip with this ID already exists in the project."""


class ChipInitializer:
    """Service class for initializing chips with proper data structures."""

    repository: ClassVar[MongoChipTopologyRepository] = MongoChipTopologyRepository()

    @classmethod
    def check_chip_available(cls, chip_id: str, project_id: str | None) -> None:
        """Check the same identity as the database's unique chip index."""
        if cls.repository.chip_exists(project_id, chip_id):
            raise ChipAlreadyExistsError(f"Chip {chip_id} already exists in this project")

    @staticmethod
    def _bi_direction(edges: list[list[int]]) -> list[tuple[int, int]]:
        """Convert edges to bi-directional tuples.

        Args:
        ----
            edges: List of edge pairs [q1, q2]

        Returns:
        -------
            List of bi-directional edge tuples

        """
        result = []
        for edge in edges:
            result.append((edge[0], edge[1]))
            result.append((edge[1], edge[0]))
        return result

    @staticmethod
    def _load_topology(topology_id: str | None, size: int) -> tuple[str, TopologyDefinition]:
        if topology_id is None:
            topology_id = f"square-lattice-mux-{size}"
        try:
            return topology_id, load_topology(topology_id)
        except FileNotFoundError as e:
            msg = f"Topology '{topology_id}' not found"
            raise ValueError(msg) from e

    @classmethod
    def create_chip(
        cls,
        username: str,
        chip_id: str,
        size: int,
        project_id: str | None = None,
        topology_id: str | None = None,
    ) -> ChipModel:
        """Create a new chip with full initialization.

        This method stores the chip, then one empty qubit row per topology qubit and one
        empty coupling row per directed topology edge.

        Args:
        ----
            username: Username creating the chip
            chip_id: Unique chip identifier
            size: Chip size (number of qubits)
            project_id: Project ID for multi-tenancy
            topology_id: Topology template ID; ``square-lattice-mux-<size>`` when omitted

        Returns:
        -------
            The created chip

        Raises:
        ------
            ValueError: If topology not found or chip_id already exists

        """
        topology_id, topology = cls._load_topology(topology_id, size)
        if size != topology.num_qubits:
            msg = f"Size {size} does not match topology num_qubits {topology.num_qubits}"
            raise ValueError(msg)

        cls.check_chip_available(chip_id, project_id)

        try:
            chip = cls.repository.create_chip(
                project_id=project_id,
                chip_id=chip_id,
                username=username,
                size=size,
                topology_id=topology_id,
                qids=[f"{qid}" for qid in topology.qubits],
                coupling_ids=cls._coupling_ids(cls._bi_direction(topology.couplings)),
            )
        except DuplicateChipError as exc:
            raise ChipAlreadyExistsError(f"Chip {chip_id} already exists in this project") from exc

        logger.info(
            "Successfully created chip %s for user %s (project=%s) with topology %s",
            chip_id,
            username,
            project_id,
            topology_id,
        )
        return chip

    @staticmethod
    def _coupling_ids(edges: list[tuple[int, int]]) -> list[str]:
        """The stored ``qid`` of each directed edge, ``"<a>-<b>"``."""
        return [f"{a}-{b}" for a, b in edges]

    @classmethod
    def ensure_topology_documents(
        cls,
        *,
        project_id: str,
        chip_id: str,
        topology_id: str | None,
        size: int,
    ) -> tuple[int, int]:
        """Create missing qubit/coupling skeleton rows for a chip topology.

        Existing rows are left untouched so calibration data and notes are preserved.
        """
        chip = cls.repository.find_chip(project_id, chip_id)
        if chip is None:
            raise ValueError(f"Chip {chip_id} not found")

        topology_id, topology = cls._load_topology(topology_id, size)
        if size != topology.num_qubits:
            msg = f"Size {size} does not match topology num_qubits {topology.num_qubits}"
            raise ValueError(msg)

        existing_qubits = cls.repository.qubit_ids(project_id, chip_id)
        created_qubits = cls.repository.insert_qubits(
            project_id=project_id,
            chip_id=chip_id,
            username=chip.username,
            qids=[f"{qid}" for qid in topology.qubits if f"{qid}" not in existing_qubits],
        )

        existing_couplings = cls.repository.coupling_ids(project_id, chip_id)
        created_couplings = cls.repository.insert_couplings(
            project_id=project_id,
            chip_id=chip_id,
            username=chip.username,
            coupling_ids=[
                coupling_id
                for coupling_id in cls._coupling_ids(cls._bi_direction(topology.couplings))
                if coupling_id not in existing_couplings
            ],
        )

        if created_qubits or created_couplings:
            logger.info(
                "Created missing topology documents for chip %s: %d qubits, %d couplings",
                chip_id,
                created_qubits,
                created_couplings,
            )
        return created_qubits, created_couplings

    @classmethod
    def ensure_qubit_document(cls, *, project_id: str, chip_id: str, qid: str) -> None:
        """Create a topology-valid empty qubit row when the chip has none with ``qid``."""
        if cls.repository.qubit_exists(project_id, chip_id, qid):
            return

        chip = cls.repository.find_chip(project_id, chip_id)
        if chip is None:
            raise ValueError(f"Chip {chip_id} not found")
        _, topology = cls._load_topology(chip.topology_id, chip.size)
        try:
            topology_qid = int(qid)
        except ValueError as e:
            raise ValueError(f"Qubit {qid} is not part of topology {chip.topology_id}") from e
        if topology_qid not in topology.qubits:
            raise ValueError(f"Qubit {qid} is not part of topology {chip.topology_id}")

        cls.repository.insert_qubits(
            project_id=project_id,
            chip_id=chip_id,
            username=chip.username,
            qids=[f"{topology_qid}"],
        )

    @classmethod
    def ensure_coupling_document(cls, *, project_id: str, chip_id: str, coupling_id: str) -> None:
        """Create a topology-valid empty coupling row when the chip has none with this ID."""
        if cls.repository.coupling_exists(project_id, chip_id, coupling_id):
            return

        chip = cls.repository.find_chip(project_id, chip_id)
        if chip is None:
            raise ValueError(f"Chip {chip_id} not found")
        _, topology = cls._load_topology(chip.topology_id, chip.size)
        try:
            a, b = (int(part) for part in coupling_id.split("-", 1))
        except ValueError as e:
            raise ValueError(
                f"Coupling {coupling_id} is not part of topology {chip.topology_id}"
            ) from e
        if (a, b) not in cls._bi_direction(topology.couplings):
            raise ValueError(f"Coupling {coupling_id} is not part of topology {chip.topology_id}")

        cls.repository.insert_couplings(
            project_id=project_id,
            chip_id=chip_id,
            username=chip.username,
            coupling_ids=[f"{a}-{b}"],
        )
