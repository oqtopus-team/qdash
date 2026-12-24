"""Backend disconnect releases an existing Experiment without creating a new one."""

from unittest.mock import MagicMock

import pytest

from qdash_qubex.backend import QubexBackend
from qdash_qubex_emulator.backend import QubexEmulatorBackend


@pytest.mark.parametrize("backend_type", [QubexEmulatorBackend, QubexBackend])
def test_disconnect_is_safe_without_an_experiment(
    backend_type: type[QubexEmulatorBackend | QubexBackend],
) -> None:
    backend = backend_type({})

    backend.disconnect()

    assert not backend.is_connected


@pytest.mark.parametrize("backend_type", [QubexEmulatorBackend, QubexBackend])
def test_disconnect_releases_experiment_once(
    backend_type: type[QubexEmulatorBackend | QubexBackend],
) -> None:
    backend = backend_type({})
    experiment = MagicMock()
    backend._exp = experiment

    backend.disconnect()
    backend.disconnect()

    experiment.disconnect.assert_called_once_with()
    assert not backend.is_connected
