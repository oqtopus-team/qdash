"""Bring-up v3 (Experimental): Bring-up v2 with MUX chunks for high-parallelism QuEL-3 setups.

Experimental: do not use in production. Use the standard Bring-up template for
production calibrations.

This template runs the same tasks as Bring-up v2 (ConfigureAll, then
CheckResonatorSpectroscopy, CheckResonatorQubitMapping, CheckQubitSpectroscopy,
CheckControlAmplitude and CheckAdaptiveChevron with the same multiplexed
settings) and adds ``mux_chunk_size``. With ``execution_mode="parallel_by_mux"``,
each hardware stage's MUXes are split into chunks of at most ``mux_chunk_size``
MUXes, and every chunk runs in one worker process with one backend session:

- CheckResonatorSpectroscopy, a MUX-level task with batch execution, sweeps the
  MUXes of a chunk together: every frequency point is one measurement that reads
  out each MUX's resonators, so on QuEL-3 the instruments of all swept readout
  ports run in parallel. Each MUX's result is distributed to its members as in
  a per-MUX run.
- The other tasks run MUX by MUX within the chunk, call by call, keeping their
  ``multiplex_readout`` and ``multiplex_qubits`` behavior per MUX.

Chunks run in parallel, up to ``QDASH_MAX_PARALLEL_WORKERS`` processes. A larger
chunk starts fewer processes and backend connections, which bounds the worker's
memory on a large chip, at the cost of running a chunk's per-qubit tasks one MUX
after another. Pair it with the worker settings in ``.env.example``
(``QDASH_SKIP_FIGURE_PNG_EXPORT``, ``QDASH_DASK_WORKER_MEMORY_LIMIT``,
``QDASH_MONGO_MAX_POOL_SIZE``) when scaling up.

Suggested values: on a 9-MUX setup, compare ``1`` (one MUX per process, the
Bring-up v2 behavior), ``3`` and ``9``; on a 256-MUX QuEL-3 system, start at
``16``.

Example:
    bringupv3(
        username="alice",
        chip_id="144Q",
        mux_ids=list(range(9)),
        mux_chunk_size=3,
    )
"""

from typing import Any

from qdash.calibration import (
    BringUp,
    ConfigureAll,
    MuxTargets,
    OneQubitExecutionMode,
    TaskCall,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

# Each call keeps its task-specific acquisition settings, so the shared defaults
# do not replace the values selected for bring-up measurements.
BRINGUPV3_TASKS: list[TaskCall] = [
    TaskCall(
        name="CheckResonatorSpectroscopy",
        run={
            "shots": 1024,
            # Matches DEFAULT_RESONATOR_SPECTROSCOPY_INTERVAL: a temporary workaround for
            # qubex adding only a 1-block zero-interval guard on QuEL-1, which fails when
            # skew.yaml wait + port_wait exceeds 64 samples.
            "interval": 256,
            # resonator_assignment_order lists the four qid offsets within each MUX
            # in increasing resonator-frequency order. The default is [3, 0, 2, 1].
            # Here the order is only a provisional assignment:
            # CheckResonatorQubitMapping measures the 4x4 mapping next and writes
            # the verified resonator to each qubit.
            # "resonator_assignment_order": [0, 3, 1, 2],
            #
            # The frequency range defaults to the connected readout box's qubex
            # default: low band [5.75, 6.75, 0.002] GHz or high band
            # [9.75, 10.75, 0.002] GHz. The qubex default power range is
            # [-60, 5, 5] dB (stop is exclusive). Leave each range unset to use its
            # default, or uncomment to override it.
            # "frequency_range": sweep.arange(5.75, 6.75, 0.002),
        },
    ),
    # MUX-level few-power 1D mapping. With multiplex_readout, the resonator
    # candidates of each readout band are read out together while a qubit is
    # driven; without it, each qubit x candidate pair is measured on its own.
    # A qubit whose response is missing fails and keeps its provisional
    # readout settings. With the default continue_on_ambiguous=True, a qubit
    # whose response is ambiguous keeps them and completes with a warning; it
    # fails only when continuation is disabled or a published qubit takes its
    # provisional resonator. A mapped qubit also gets
    # qubit_frequency_window_min/max from the same traces, which narrows the
    # CheckQubitSpectroscopy sweep.
    TaskCall(
        name="CheckResonatorQubitMapping",
        run={
            # -15 and 0 dB (stop is exclusive); 0 dB is control amplitude 1.0.
            "power_range": sweep.arange(-15, 5, 15),
            # Coarse step for the broad high-power response. The drive range
            # defaults to the connected control box's qubex default band with this
            # step; uncomment to override it.
            "frequency_step": 0.020,
            # "frequency_range": sweep.arange(3.0, 5.75, 0.020),
            "shots": 512,
            "interval": 1024,
            # Experimental: read out each readout-band group of candidates at once.
            # Set to False (or comment out) to measure one qubit x candidate pair
            # at a time.
            "multiplex_readout": True,
            # Widest readout band read out at once. Left unset, it follows the
            # backend: 0.375 GHz fits QuEL-1's +/-200 MHz AWG range around a
            # centered carrier, and 0.95 GHz fits QuEL-3's 1.0 GHz readout
            # bandwidth with a 50 MHz margin. Uncomment to override it.
            # "max_readout_span_ghz": 0.375,
            # A qubit whose mapping stays ambiguous keeps its provisional readout
            # settings and completes with a warning so the later tasks still run;
            # set to False to fail it instead.
            # "continue_on_ambiguous": True,
            # Decision thresholds; see the task's run parameter descriptions.
            # "min_response_score": 5.0,
            # "min_margin_ratio": 2.0,
            # "window_width": 1.2,
        },
    ),
    TaskCall(
        name="CheckQubitSpectroscopy",
        run={
            "shots": 1024,
            "interval": 1024,
            # The frequency range defaults to the connected control box's qubex
            # default: low band [3.0, 5.75, 0.005] GHz or high band
            # [6.5, 9.75, 0.005] GHz. The qubex default power range is
            # [-60, 0, 5] dB (stop is exclusive). Leave each range unset to use its
            # default, or uncomment to override it.
            # "frequency_range": sweep.arange(3.0, 5.75, 0.005),
            # "power_range": sweep.arange(-60, 0, 10),
            # Experimental: scan the qubits of each MUX together, a readout-band
            # pair at a time. Set to False (or comment out) to measure one qubit
            # at a time.
            "multiplex_qubits": True,
        },
    ),
    TaskCall(
        name="CheckControlAmplitude",
        run={
            "shots": 8192,
            # Experimental: scan the qubits of each MUX together, a readout-band
            # pair at a time; retries rerun only the qubits not yet accepted.
            # Set to False (or comment out) to measure one qubit at a time.
            "multiplex_qubits": True,
        },
    ),
    # Keep this explicit so users can see and tune the adaptive Chevron
    # acquisition condition directly from the workflow template.
    TaskCall(
        name="CheckAdaptiveChevron",
        run={
            "shots": 256,
            # Experimental: measure the qubits of each MUX together, a
            # readout-band pair at a time. Set to False (or comment out) to
            # measure one qubit at a time.
            "multiplex_qubits": True,
            # Widest readout band measured at once (left unset: 0.375 GHz on
            # QuEL-1, 0.95 GHz on QuEL-3), and whether adjacent MUX slots may
            # pair when the diagonal pairs do not fit.
            # "max_readout_span_ghz": 0.375,
            # "allow_adjacent_multiplex": False,
        },
        # Calibration inputs normally come from the current calibration
        # parameters. Set a value here to override it for every qubit:
        # input={"coarse_control_amplitude": 0.05},
        # Set to False to keep the result as measurement history without
        # updating the current calibration parameters.
        # update_calibration_parameters=False,
    ),
]


@calibration_flow(session_name="Bring-up v3")
def bringupv3(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "parallel_by_mux",
    mux_chunk_size: int = 3,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Multiplexed bring-up with MUX chunks for high-parallelism setups (Experimental).

    Experimental: do not use in production. Use the standard Bring-up template for
    production calibrations.

    This flow runs the Bring-up v2 tasks after ConfigureAll for the selected MUXes.
    With ``execution_mode="parallel_by_mux"``, up to ``mux_chunk_size`` MUXes of a
    hardware stage share one worker process and backend session:
    CheckResonatorSpectroscopy sweeps them together, and the other tasks run MUX
    by MUX within the chunk. MUX-level tasks still produce one result per MUX,
    distributed to its members.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate (required)
        exclude_qids: Qubit IDs to exclude
        qids: Not used (for UI compatibility)
        execution_mode: How the one-qubit targets run (default: "parallel_by_mux"):
            - "parallel_by_mux": chunks of MUXes run in parallel within the
              scheduler's hardware stages
            - "parallel_by_round" and "sequential" run as in Bring-up v2 and ignore
              ``mux_chunk_size``
            "simultaneous_spectroscopy" is accepted by the type but cannot run this
            task list: CheckResonatorQubitMapping does not support batch execution,
            so the step is rejected before any hardware work.
        mux_chunk_size: MUXes of a hardware stage that share one worker process
            (default 3, at least 1). ``1`` runs each MUX in its own process, as
            Bring-up v2 does. For a 9-MUX test, try ``1``, ``3`` and ``9``; for a
            256-MUX QuEL-3 run, start at ``16``.
        flow_name: Saved flow name QDash injects at launch; keep it in the signature
            and do not pass it on (session.run reads the launch name itself)
        project_id: Project ID (auto-injected)

    Returns:
        Pipeline results with bring-up step outputs
    """
    if mux_ids is None:
        raise ValueError("mux_ids is required; select MUX targets before running this flow")
    if exclude_qids is None:
        exclude_qids = []

    targets = MuxTargets(mux_ids=mux_ids, exclude_qids=exclude_qids)

    default_run_parameters: dict[str, Any] = {
        "readout_duration": 1024,
        "interval": 150 * 1024,
    }
    steps = [
        ConfigureAll(),
        BringUp(
            execution_mode=execution_mode,
            tasks=BRINGUPV3_TASKS,
            mux_chunk_size=mux_chunk_size,
        ),
    ]

    context = resolve_calib_context(username, chip_id, project_id=project_id)
    session = CalibrationSession.from_context(context)
    return session.run(
        targets=targets,
        steps=steps,
        default_run_parameters=default_run_parameters,
        tags=tags,
    )
