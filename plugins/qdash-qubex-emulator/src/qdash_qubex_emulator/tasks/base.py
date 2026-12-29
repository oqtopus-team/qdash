from qdash.plugin_sdk import BaseTask
from qdash.plugin_sdk.qubit import qid_to_label


class QubexEmulatorTask(BaseTask):
    """Base class of the tasks the ``qubex_emulator`` backend implements itself.

    The base itself has no ``name``, so it is not a task.
    """

    backend: str = "qubex_emulator"

    def get_label(self, qid: str, num_qubits: int = 64) -> str:
        """Convert qubit ID to label.

        Args:
        ----
            qid: Qubit ID (as string)
            num_qubits: Total number of qubits in the system (default: 64)

        Returns:
        -------
            The qubit label string (e.g., "Q00", "Q01", etc.)

        """
        return str(qid_to_label(qid, num_qubits))
