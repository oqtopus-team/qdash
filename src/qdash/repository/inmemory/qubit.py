"""In-memory implementation of QubitCalibrationRepository for testing.

This module provides a mock implementation that stores qubit calibration data in memory,
useful for unit testing without requiring a MongoDB instance.
"""

from qdash.datamodel.qubit import QubitModel


class InMemoryQubitCalibrationRepository:
    """In-memory implementation of QubitCalibrationRepository for testing.

    This implementation stores qubit calibration data in a dictionary,
    making it suitable for unit tests that don't require a real database.

    Example
    -------
        >>> from qdash.datamodel.qubit import QubitModel
        >>> repo = InMemoryQubitCalibrationRepository()
        >>> qubit = QubitModel(qid="0", chip_id="chip_1", ...)
        >>> repo.add_qubit("alice", qubit)
        >>> found = repo.find_one(username="alice", qid="0", chip_id="chip_1")
        >>> assert found is not None

    """

    def __init__(self) -> None:
        """Initialize with empty storage."""
        self._qubits: dict[str, QubitModel] = {}

    def _make_key(self, username: str, qid: str, chip_id: str | None) -> str:
        """Create storage key from identifiers."""
        return f"{username}:{chip_id or 'default'}:{qid}"

    def find_one(
        self,
        *,
        username: str,
        qid: str,
        chip_id: str,
    ) -> QubitModel | None:
        """Find a qubit by identifiers.

        Parameters
        ----------
        username : str
            The username
        qid : str
            The qubit identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        QubitModel | None
            The qubit model if found, None otherwise

        """
        key = self._make_key(username, qid, chip_id)
        return self._qubits.get(key)

    def add_qubit(self, username: str, qubit: QubitModel) -> None:
        """Add a qubit for testing (test helper).

        Parameters
        ----------
        username : str
            The username
        qubit : QubitModel
            The qubit to add

        """
        key = self._make_key(username, qubit.qid, qubit.chip_id)
        self._qubits[key] = qubit

    def clear(self) -> None:
        """Clear all stored qubits (useful for test setup/teardown)."""
        self._qubits.clear()
