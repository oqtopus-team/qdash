"""An averaged one-dimensional sweep, played on one qubit or on several simultaneously.

T1, Hahn echo and power Rabi share one program shape: retune the qubit's channels, then for
every repetition and every sweep point drive the qubit, align its channels, read it out, and
let it relax. :func:`sweep_program` writes that program for any number of qubits: each qubit
plays its own drive with the shared sweep variable, every readout starts once all drives
have ended, and each qubit saves its own ``I`` and ``Q`` streams. With one qubit it emits the
same statements as a single-qubit program. ``qm.qua`` is imported only while building.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from qdash_qm.backend import BuiltProgram, batch_stream_name
from qdash_qm.tasks.base import Retuning
from qdash_qm.tasks.qua_compat import declare_output_stream, settle_channels

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from qdash_qm.backend import QuaProgramRequest

__all__ = ["QubitSweep", "batch_sweep", "shared_parameter", "sweep_program"]


@dataclass(frozen=True)
class QubitSweep:
    """What one qubit plays in a sweep program.

    Attributes:
        qubit: The QuAM qubit object, with ``xy`` and ``resonator`` channels.
        drive: Emits the statements before the qubit's readout, given the qubit and the
            sweep variable.
        retuning: The frequency updates played once before the sweep.
        metadata: Facts the builder read for the qubit, kept with its data.

    """

    qubit: Any
    drive: Callable[[Any, Any], None]
    retuning: Retuning = field(default_factory=Retuning)
    metadata: Mapping[str, Any] = field(default_factory=dict)


def sweep_program(
    sweeps: Sequence[QubitSweep],
    *,
    variable: Literal["int", "fixed"],
    values: Sequence[Any],
    n_avg: int,
    relaxation_ns: int,
    readout_operation: str,
    stream_names: Sequence[tuple[str, str]],
) -> Any:
    """Return the QUA program that sweeps ``values`` on every qubit of ``sweeps`` at once.

    ``stream_names`` holds the names of each qubit's averaged ``I`` and ``Q`` streams.
    """
    from qm.qua import align, declare, fixed, for_, for_each_, program, save, stream_processing

    points = len(values)
    channels = [name for s in sweeps for name in (s.qubit.xy.name, s.qubit.resonator.name)]
    with program() as prog:
        n = declare(int)
        swept = declare(int if variable == "int" else fixed)
        outputs = [
            (declare(fixed), declare(fixed), declare_output_stream(), declare_output_stream())
            for _ in sweeps
        ]
        for sweep in sweeps:
            sweep.retuning.apply()
        with for_(n, 0, n < n_avg, n + 1), for_each_(swept, list(values)):
            for sweep in sweeps:
                sweep.drive(sweep.qubit, swept)
            align(*channels)
            for sweep, (i, q, i_stream, q_stream) in zip(sweeps, outputs, strict=True):
                sweep.qubit.resonator.measure(readout_operation, qua_vars=(i, q))
                save(i, i_stream)
                save(q, q_stream)
            settle_channels(channels, relaxation_ns)
        with stream_processing():
            for (i_name, q_name), (_, _, i_stream, q_stream) in zip(
                stream_names, outputs, strict=True
            ):
                i_stream.buffer(points).average().save(i_name)
                q_stream.buffer(points).average().save(q_name)
    return prog


def shared_parameter(requests: Sequence[QuaProgramRequest], name: str) -> Any:
    """The value of parameter ``name`` every request of one program shares.

    Raises:
        ValueError: If two requests differ in it.

    """
    values = {repr(request.parameters[name]) for request in requests}
    if len(values) > 1:
        raise ValueError(
            f"QUA batch {requests[0].name} needs one {name} for every qubit, got {sorted(values)}"
        )
    return requests[0].parameters[name]


def batch_sweep(
    requests: Sequence[QuaProgramRequest],
    qubit_sweep: Callable[[Any, QuaProgramRequest], QubitSweep],
    *,
    variable: Literal["int", "fixed"],
    values: Sequence[Any],
    readout_operation: str = "readout",
) -> Callable[[Sequence[Any]], BuiltProgram]:
    """The builder of one program that sweeps ``values`` on the qubits of ``requests``.

    ``qubit_sweep`` makes a qubit's part from its QuAM qubit and its own request, so each
    qubit keeps its stored frequencies; the repetitions and relaxation are shared.

    Raises:
        ValueError: If the requests differ in ``n_avg`` or ``relaxation_ns``.

    """
    n_avg = shared_parameter(requests, "n_avg")
    relaxation_ns = shared_parameter(requests, "relaxation_ns")

    def build(qubits: Sequence[Any]) -> BuiltProgram:
        sweeps = [
            qubit_sweep(qubit, request) for qubit, request in zip(qubits, requests, strict=True)
        ]
        program = sweep_program(
            sweeps,
            variable=variable,
            values=values,
            n_avg=n_avg,
            relaxation_ns=relaxation_ns,
            readout_operation=readout_operation,
            stream_names=[
                (batch_stream_name("I", index), batch_stream_name("Q", index))
                for index in range(len(sweeps))
            ],
        )
        return BuiltProgram(
            program=program,
            metadata={
                request.qubit: dict(sweep.metadata)
                for request, sweep in zip(requests, sweeps, strict=True)
            },
        )

    return build
