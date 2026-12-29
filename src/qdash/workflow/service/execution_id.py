"""Execution IDs for workflow code that names an Execution itself."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.repository import execution_id as _repository_execution_id
from qdash.repository.initialize import initialize_repository

if TYPE_CHECKING:
    from qdash.repository.protocols import ExecutionCounterRepository


def generate_execution_id(
    username: str,
    chip_id: str,
    project_id: str | None = None,
    counter_repo: ExecutionCounterRepository | None = None,
) -> str:
    """Generate the next ``YYYYMMDD-NNN`` execution ID of the chip.

    See :func:`qdash.repository.execution_id.generate_execution_id`. Without a
    ``counter_repo``, connects this process to the database first unless it already is.
    """
    if counter_repo is None:
        initialize_repository()
    return _repository_execution_id.generate_execution_id(
        username, chip_id, project_id=project_id, counter_repo=counter_repo
    )
