"""Experiment-level descriptions the tasks hand to the backend, and the data it returns.

A task does not build a generic pulse sequence. It describes one experiment (which QuAM
qubit, which sweep, how many averages) with a frozen dataclass from this module, and the
backend's runner turns it into the matching native QUA program
(:mod:`qdash_qm.backend.qua_programs`) on a real cluster, or into synthetic data in the
offline tests. :class:`ExperimentResult` is that execution boundary's only output.

This module imports only NumPy and the standard library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Final

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Mapping

# QUA durations are in clock cycles of 4 ns, and wait() needs at least 4 cycles.
CLOCK_CYCLE_NS: Final = 4
MIN_WAIT_NS: Final = 16


def _check_common(n_avg: int, relaxation_ns: int, qubit: str) -> None:
    if not qubit:
        raise ValueError("An experiment needs a QuAM qubit name")
    if isinstance(n_avg, bool) or not isinstance(n_avg, int) or n_avg < 1:
        raise ValueError(f"n_avg must be a positive integer, got {n_avg!r}")
    if (
        isinstance(relaxation_ns, bool)
        or not isinstance(relaxation_ns, int)
        or relaxation_ns < MIN_WAIT_NS
        or relaxation_ns % CLOCK_CYCLE_NS
    ):
        raise ValueError(
            f"relaxation_ns must be a multiple of {CLOCK_CYCLE_NS} ns of at least "
            f"{MIN_WAIT_NS} ns, got {relaxation_ns!r}"
        )


def _check_sweep(name: str, values: tuple[object, ...]) -> None:
    if len(values) < 2:
        raise ValueError(f"{name} needs at least two points")
    integers = [v for v in values if isinstance(v, int) and not isinstance(v, bool)]
    if len(integers) != len(values):
        raise ValueError(f"{name} must hold integers")
    if any(b <= a for a, b in pairwise(integers)):
        raise ValueError(f"{name} must be strictly increasing")


@dataclass(frozen=True)
class T1Experiment:
    """Pi pulse, variable wait, readout: the energy relaxation measurement.

    Attributes:
        qubit: QuAM qubit name.
        delays_ns: Waits between the pi pulse and the readout, in ns: strictly increasing
            multiples of 4 ns, at least 16 ns.
        n_avg: Repetitions averaged in real time on the controller.
        relaxation_ns: Wait after each readout so the qubit returns to its ground state.
        pi_operation: QuAM operation of the qubit's ``xy`` channel that flips it.
        readout_operation: QuAM operation of the qubit's ``resonator`` channel.

    """

    kind: ClassVar[str] = "t1"

    qubit: str
    delays_ns: tuple[int, ...]
    n_avg: int
    relaxation_ns: int
    pi_operation: str = "x180"
    readout_operation: str = "readout"

    def __post_init__(self) -> None:
        """Validate the sweep against QUA timing rules.

        Raises:
            ValueError: If a delay is off the 4 ns grid or below 16 ns, or a count is invalid.

        """
        _check_common(self.n_avg, self.relaxation_ns, self.qubit)
        _check_sweep("delays_ns", self.delays_ns)
        if self.delays_ns[0] < MIN_WAIT_NS or any(d % CLOCK_CYCLE_NS for d in self.delays_ns):
            raise ValueError(
                f"delays_ns must be multiples of {CLOCK_CYCLE_NS} ns of at least {MIN_WAIT_NS} ns"
            )

    @property
    def delays_cycles(self) -> list[int]:
        """The delays in QUA clock cycles."""
        return [d // CLOCK_CYCLE_NS for d in self.delays_ns]


@dataclass(frozen=True)
class ResonatorSpectroscopyExperiment:
    """Readout pulse swept in frequency around the resonator's current frequency.

    Attributes:
        qubit: QuAM qubit name whose ``resonator`` channel is swept.
        detunings_hz: Offsets from the resonator's configured intermediate frequency, in Hz,
            strictly increasing.
        n_avg: Repetitions averaged in real time on the controller.
        relaxation_ns: Wait after each readout so the resonator rings down.
        readout_operation: QuAM operation of the qubit's ``resonator`` channel.

    """

    kind: ClassVar[str] = "resonator_spectroscopy"

    qubit: str
    detunings_hz: tuple[int, ...]
    n_avg: int
    relaxation_ns: int
    readout_operation: str = "readout"

    def __post_init__(self) -> None:
        """Validate the sweep.

        Raises:
            ValueError: If the sweep is not strictly increasing integers or a count is invalid.

        """
        _check_common(self.n_avg, self.relaxation_ns, self.qubit)
        _check_sweep("detunings_hz", self.detunings_hz)


Experiment = T1Experiment | ResonatorSpectroscopyExperiment


@dataclass(frozen=True)
class ExperimentResult:
    """The averaged IQ data of one experiment, the boundary between execution and analysis.

    Attributes:
        experiment: What ran.
        axes: Each sweep in physical units (``delay_ns``, ``frequency_hz``), one entry per
            point of ``iq``.
        iq: Averaged demodulated signal ``I + 1j * Q`` per sweep point, in the controller's
            arbitrary units.
        metadata: Facts about the run worth keeping (job id, resonator RF frequency).

    """

    experiment: Experiment
    axes: Mapping[str, np.ndarray]
    iq: np.ndarray
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the arrays and check that every axis matches the data.

        Raises:
            ValueError: If ``iq`` is not one-dimensional or an axis has another length.

        """
        iq = np.array(self.iq, dtype=np.complex128)
        if iq.ndim != 1:
            raise ValueError(f"ExperimentResult.iq must be one-dimensional, got {iq.shape}")
        iq.setflags(write=False)
        axes: dict[str, np.ndarray] = {}
        for name, values in self.axes.items():
            array = np.array(values, dtype=np.float64)
            if array.shape != iq.shape:
                raise ValueError(
                    f"ExperimentResult axis {name!r} has shape {array.shape}, data {iq.shape}"
                )
            array.setflags(write=False)
            axes[name] = array
        object.__setattr__(self, "iq", iq)
        object.__setattr__(self, "axes", MappingProxyType(axes))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))
