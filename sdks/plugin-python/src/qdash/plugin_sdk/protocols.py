"""Structural types for the QDash server objects that plugin hooks receive.

QDash passes its own objects to ``BaseBackend`` and ``BackendManifest`` hooks. These
protocols name the members a plugin may rely on, so a plugin type-checks against this
package alone and QDash's classes satisfy them without importing it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["ExecutionConfigProtocol", "MuxMappingProtocol", "TaskDescriptorProtocol"]


class MuxMappingProtocol(Protocol):
    """A chip's resolved MUX membership: QDash's ``qdash.common.mux_mapping.MuxMapping``."""

    @property
    def unbounded(self) -> bool:
        """Whether the mapping follows the legacy ``qid // 4`` rule for any qubit."""
        ...

    @property
    def source(self) -> str:
        """Where membership comes from: ``"explicit"``, ``"legacy_topology"`` or ``"legacy"``."""
        ...

    @property
    def mux_ids(self) -> Sequence[int]:
        """Known MUX IDs in ascending order; empty for an unbounded mapping."""
        ...

    @property
    def standalone_qids(self) -> Sequence[str]:
        """Known qubits outside every MUX, in ascending numeric order."""
        ...

    def qids_of(self, mux_id: int) -> tuple[str, ...]:
        """Member qubits of MUX ``mux_id`` in local slot order."""
        ...

    def label(self) -> str:
        """Name of the mapping's source for messages."""
        ...


class ExecutionConfigProtocol(Protocol):
    """The calibration execution a backend prepares for: QDash's ``CalibConfig``."""

    @property
    def username(self) -> str:
        """User who started the execution."""
        ...

    @property
    def chip_id(self) -> str:
        """Chip the execution calibrates."""
        ...

    @property
    def calib_data_path(self) -> str:
        """Directory where the execution stores its calibration data."""
        ...

    @property
    def execution_id(self) -> str:
        """Identifier of the execution."""
        ...

    @property
    def project_id(self) -> str | None:
        """Project the execution belongs to."""
        ...


class TaskDescriptorProtocol(Protocol):
    """A calibration task whose results a backend may persist."""

    @property
    def backend(self) -> str:
        """Backend the task was written for."""
        ...
