"""The ``minimal_lab`` backend, wired to an in-memory mock controller.

Replace :class:`MockController` with the client of your own control software and keep the
``MinimalLabBackend`` methods; QDash drives a backend only through them.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend

if TYPE_CHECKING:
    from qdash.plugin_sdk import BackendSessionConfig


class MockController:
    """Synthetic qubits with fixed parameters, so every measurement is deterministic."""

    def resonator_frequency(self, qid: str) -> float:
        """Readout resonator frequency of qubit ``qid`` in GHz."""
        return 10.0 + 0.02 * _index(qid)

    def pi_amplitude(self, qid: str) -> float:
        """Drive amplitude in a.u. that flips qubit ``qid``."""
        return 0.2 + 0.01 * _index(qid)

    def measure_reflection(self, qid: str, frequency: float) -> float:
        """Reflected readout power at ``frequency`` GHz: a Lorentzian dip 2 MHz wide."""
        detuning_mhz = (frequency - self.resonator_frequency(qid)) * 1e3
        return 1.0 - 0.8 / (1.0 + detuning_mhz**2)

    def measure_excited_population(self, qid: str, amplitude: float, readout: float) -> float:
        """Excited population after a drive of ``amplitude``, read out at ``readout`` GHz."""
        detuning_mhz = (readout - self.resonator_frequency(qid)) * 1e3
        contrast = 1.0 / (1.0 + detuning_mhz**2)
        return contrast * math.sin(math.pi / 2 * amplitude / self.pi_amplitude(qid)) ** 2


def _index(qid: str) -> int:
    return int(qid) if qid.isdigit() else 0


class MinimalLabBackend(BaseBackend):
    """Backend QDash builds from the session config of each calibration execution.

    The config needs only ``chip_id``; ``backend_options`` carries the ``plugins.yaml``
    options of the backend merged with the run's own.
    """

    name = "minimal_lab"
    sdk_api_version = "1.0.0"

    def __init__(self, config: BackendSessionConfig) -> None:
        self.chip_id = config["chip_id"]
        self.options = dict(config.get("backend_options") or {})
        self._controller: MockController | None = None

    @override
    def connect(self) -> None:
        self.get_instance()

    @override
    def disconnect(self) -> None:
        self._controller = None

    @property
    @override
    def is_connected(self) -> bool:
        return self._controller is not None

    @override
    def version(self) -> str:
        return "minimal_lab 0.1.0"

    @override
    def get_instance(self) -> MockController:
        if self._controller is None:
            self._controller = MockController()
        return self._controller
