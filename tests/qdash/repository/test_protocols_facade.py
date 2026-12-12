"""Tests for the ``qdash.repository.protocols`` compatibility facade."""

from typing import Protocol

import pytest

import qdash.repository.protocols as protocols

EXPECTED_PROTOCOLS = {
    "AgentContextRepository",
    "CalibDataSaver",
    "CalibrationNoteRepository",
    "ChipHistoryRepository",
    "ChipRepository",
    "CouplingCalibrationRepository",
    "ExecutionCounterRepository",
    "ExecutionLockRepository",
    "ExecutionRepository",
    "NetCDFArtifact",
    "QubitCalibrationRepository",
    "TaskRepository",
    "TaskResultHistoryRepository",
    "UserRepository",
}


def test_facade_exports_every_protocol() -> None:
    assert set(protocols.__all__) == EXPECTED_PROTOCOLS


@pytest.mark.parametrize("name", sorted(EXPECTED_PROTOCOLS))
def test_exported_protocol_is_runtime_checkable(name: str) -> None:
    protocol = getattr(protocols, name)

    assert issubclass(protocol, Protocol)
    # isinstance() raises TypeError unless the protocol is @runtime_checkable.
    assert not isinstance(object(), protocol)


def test_repository_package_reexports_facade_protocols() -> None:
    import qdash.repository as repository

    for name in EXPECTED_PROTOCOLS:
        assert getattr(repository, name) is getattr(protocols, name)
