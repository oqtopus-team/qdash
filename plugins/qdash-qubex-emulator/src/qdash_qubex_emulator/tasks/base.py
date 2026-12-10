from typing import TYPE_CHECKING

from typing_extensions import override

from qdash.common.domain.qubit import qid_to_label
from qdash.plugin_sdk import BaseTask, RunResult, batch_run_stub

if TYPE_CHECKING:
    from qdash_qubex_emulator.backend import QubexEmulatorBackend


class QubexEmulatorTask(BaseTask):
    """Base class of the tasks the ``qubex_emulator`` backend implements itself.

    Concrete subclasses with a ``name`` register under ``BaseTask.registry["qubex_emulator"]``.
    """

    backend: str = "qubex_emulator"
    # name is empty to prevent registration in BaseTask.registry
    # Only concrete subclasses with a name should be registered

    @override
    @batch_run_stub
    def batch_run(self, backend: "QubexEmulatorBackend", qids: list[str]) -> RunResult:
        """Default implementation for batch run.

        Most emulator tasks do not support batch execution and should use the run method instead.
        Override this method in subclasses that support batch processing.

        Args:
        ----
            backend: Qubex emulator backend
            qids: list of qubit IDs

        Raises:
        ------
            NotImplementedError: Always raised for tasks that don't support batch execution

        """
        raise NotImplementedError(
            f"Batch run is not implemented for {self.name} task. Use run method instead."
        )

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
