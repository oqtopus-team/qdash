"""Native QUA programs for the ``qm`` experiments.

Each builder imports ``qm.qua`` when it is called, so importing this module never needs the
``backend`` extra; only :func:`qdash_qm.backend.runtime.open_qm_runner`, which checks for the
extra first, hands the builders to a runner. Each builder drives the
QuAM channels of one qubit directly (``play``, ``wait``, ``measure``, ``update_frequency``),
so the programs use whatever the QuAM state defines (pulses, integration weights, active
reset elements) without translating a generic pulse sequence. Both programs average in real
time on the controller and save the averaged ``I`` and ``Q`` streams.
"""

from __future__ import annotations

from typing import Any, Final

import numpy as np

from qdash_qm.backend.runtime import BuiltProgram
from qdash_qm.experiments import (
    CLOCK_CYCLE_NS,
    Experiment,
    ResonatorSpectroscopyExperiment,
    T1Experiment,
)

# The OPX accepts intermediate frequencies up to 500 MHz in magnitude.
MAX_INTERMEDIATE_FREQUENCY_HZ: Final = 500_000_000


def t1_program(experiment: T1Experiment, qubit: Any) -> BuiltProgram:
    """Pi pulse, variable wait, readout, averaged ``n_avg`` times per delay."""
    from qm.qua import (
        align,
        declare,
        declare_stream,
        fixed,
        for_,
        for_each_,
        program,
        save,
        stream_processing,
    )

    xy, resonator = qubit.xy, qubit.resonator
    points = len(experiment.delays_ns)
    with program() as prog:
        n = declare(int)
        delay = declare(int)
        i = declare(fixed)
        q = declare(fixed)
        i_stream = declare_stream()
        q_stream = declare_stream()
        with for_(n, 0, n < experiment.n_avg, n + 1), for_each_(delay, experiment.delays_cycles):
            xy.play(experiment.pi_operation)
            xy.wait(delay)
            align(xy.name, resonator.name)
            resonator.measure(experiment.readout_operation, qua_vars=(i, q))
            resonator.wait(experiment.relaxation_ns // CLOCK_CYCLE_NS)
            save(i, i_stream)
            save(q, q_stream)
            # The next pi pulse waits for the relaxation the resonator just played.
            align(xy.name, resonator.name)
        with stream_processing():
            i_stream.buffer(points).average().save("I")
            q_stream.buffer(points).average().save("Q")
    return BuiltProgram(
        program=prog,
        axes={"delay_ns": np.asarray(experiment.delays_ns, dtype=np.float64)},
    )


def _rf_frequency(channel: Any) -> float:
    """Return the RF frequency a QuAM channel is configured at, in Hz."""
    rf = getattr(channel, "RF_frequency", None)
    if isinstance(rf, (int, float)) and not isinstance(rf, bool):
        return float(rf)
    raise ValueError(
        f"QuAM channel {getattr(channel, 'name', channel)!r} has no numeric RF_frequency"
    )


def resonator_spectroscopy_program(
    experiment: ResonatorSpectroscopyExperiment, qubit: Any
) -> BuiltProgram:
    """Readout pulse swept in intermediate frequency around the resonator's current one.

    Raises:
        ValueError: If a swept intermediate frequency leaves the OPX range, or the channel
            reports no RF frequency.

    """
    resonator = qubit.resonator
    center_if = int(resonator.intermediate_frequency)
    rf = _rf_frequency(resonator)
    frequencies = [center_if + d for d in experiment.detunings_hz]
    if max(abs(f) for f in frequencies) > MAX_INTERMEDIATE_FREQUENCY_HZ:
        raise ValueError(
            f"Resonator spectroscopy on {experiment.qubit} sweeps intermediate frequencies "
            f"beyond ±{MAX_INTERMEDIATE_FREQUENCY_HZ / 1e6:.0f} MHz"
        )
    from qm.qua import (
        declare,
        declare_stream,
        fixed,
        for_,
        for_each_,
        program,
        save,
        stream_processing,
    )

    points = len(frequencies)
    with program() as prog:
        n = declare(int)
        frequency = declare(int)
        i = declare(fixed)
        q = declare(fixed)
        i_stream = declare_stream()
        q_stream = declare_stream()
        with for_(n, 0, n < experiment.n_avg, n + 1), for_each_(frequency, frequencies):
            resonator.update_frequency(frequency)
            resonator.measure(experiment.readout_operation, qua_vars=(i, q))
            resonator.wait(experiment.relaxation_ns // CLOCK_CYCLE_NS)
            save(i, i_stream)
            save(q, q_stream)
        with stream_processing():
            i_stream.buffer(points).average().save("I")
            q_stream.buffer(points).average().save("Q")
    return BuiltProgram(
        program=prog,
        axes={
            "frequency_hz": rf + np.asarray(experiment.detunings_hz, dtype=np.float64),
        },
        metadata={
            "resonator_rf_frequency_hz": rf,
            "resonator_intermediate_frequency_hz": center_if,
        },
    )


def build_program(experiment: Experiment, qubit: Any) -> BuiltProgram:
    """Return the QUA program of ``experiment`` on QuAM ``qubit``.

    Raises:
        TypeError: If the experiment has no program builder.

    """
    if isinstance(experiment, T1Experiment):
        return t1_program(experiment, qubit)
    if isinstance(experiment, ResonatorSpectroscopyExperiment):
        return resonator_spectroscopy_program(experiment, qubit)
    raise TypeError(f"No QUA program for {type(experiment).__name__}")
