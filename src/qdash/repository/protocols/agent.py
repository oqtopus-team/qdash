"""Agent chat-context repository protocol."""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class AgentContextRepository(Protocol):
    """Read-only records the Agent builds a task-result chat context from.

    Records are returned as stored and read by attribute; the Agent formats them itself.
    Lists are newest first unless a method says otherwise. Every read is scoped to the
    project named by its first argument, so chip and qubit IDs shared across projects
    never mix their records.
    """

    def load_latest_installed_chip(self, project_id: str) -> Any | None:
        """The most recently installed chip, or None."""
        ...

    def load_chip(self, project_id: str, chip_id: str) -> Any | None:
        """The chip with ``chip_id``, or None."""
        ...

    def load_qubit(self, project_id: str, chip_id: str, qid: str) -> Any | None:
        """The qubit ``qid`` of a chip, or None."""
        ...

    def load_coupling(self, project_id: str, chip_id: str, coupling_id: str) -> Any | None:
        """The coupling ``coupling_id`` of a chip, or None."""
        ...

    def load_task_result(self, project_id: str, task_id: str) -> Any | None:
        """The task result with ``task_id``, or None."""
        ...

    def load_completed_task_history(
        self, project_id: str, task_name: str, chip_id: str, qid: str, last_n: int
    ) -> list[Any]:
        """The latest ``last_n`` completed runs of a task on one qubit."""
        ...

    def load_parameter_versions(
        self, project_id: str, parameter_name: str, qid: str, chip_id: str, last_n: int
    ) -> list[Any]:
        """The latest ``last_n`` versions of a qubit parameter."""
        ...

    def load_parameter_timeseries_docs(
        self, project_id: str, parameter_name: str, chip_id: str, qid: str, last_n: int
    ) -> list[Any]:
        """The latest ``last_n`` completed results of one qubit that output a parameter."""
        ...

    def load_chip_parameter_timeseries_docs(
        self,
        project_id: str,
        parameter_name: str,
        chip_id: str,
        last_n: int,
        qids: list[str] | None,
    ) -> list[Any]:
        """Completed results that output a parameter, for ``qids`` or the whole chip."""
        ...

    def load_qubits_for_chip(self, project_id: str, chip_id: str) -> list[Any]:
        """Every qubit of a chip."""
        ...

    def load_execution_history_docs(
        self, project_id: str, chip_id: str, status: str | None, tags: list[str] | None, last_n: int
    ) -> list[Any]:
        """The latest ``last_n`` executions of a chip, filtered by status and tags."""
        ...

    def load_task_results(
        self,
        project_id: str,
        chip_id: str,
        task_name: str | None,
        qid: str | None,
        status: str | None,
        execution_id: str | None,
        last_n: int,
    ) -> list[Any]:
        """The latest ``last_n`` task results of a chip matching the given filters."""
        ...

    def load_calibration_notes(
        self,
        project_id: str,
        chip_id: str,
        execution_id: str | None,
        task_id: str | None,
        last_n: int,
    ) -> list[Any]:
        """The latest ``last_n`` calibration notes of a chip matching the given filters."""
        ...

    def load_distinct_output_parameter_names(
        self, project_id: str, chip_id: str, qid: str | None
    ) -> list[str] | None:
        """The distinct output parameter names of a chip's completed results."""
        ...

    def load_output_parameter_name_fallback_docs(
        self, project_id: str, chip_id: str, qid: str | None
    ) -> list[Any]:
        """Completed results to collect output parameter names from without ``distinct``."""
        ...
