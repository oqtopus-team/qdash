"""Bring-up v3 (Experimental): two-step bring-up for high-parallelism QuEL-3 setups.

Experimental: do not use in production. Use the standard Bring-up template for
production calibrations.

This template runs the Bring-up v2 tasks, with the same settings, in two steps
after ``ConfigureAll``:

1. ``bringup_batch`` (``execution_mode="parallel_batch"``) runs
   CheckResonatorSpectroscopy and CheckResonatorQubitMapping (MUX-level), then
   CheckQubitSpectroscopy and CheckControlAmplitude (qubit-level), all with
   batch execution. The scheduler puts MUXes that share no port in one
   stage (on QuEL-3, MUXes on different ports of one box run together), keeps
   the MUXes of one box in one worker process, and packs those box-atomic
   blocks into at most ``max_parallel_workers`` chunks. Each chunk sweeps its
   MUXes' resonators together, one measurement per frequency point; the
   mapping's initial sweep then drives one local slot of every MUX at a time
   while reading out each MUX's readout band, and its retries run per MUX.
   Each MUX's result is distributed to its members. The qubit-level tasks run
   once over the qubits of every MUX in the chunk that are still active; with
   ``multiplex_qubits`` they scan the same readout-band pair of every MUX at
   once. A chunk whose process fails fails only its own MUXes, and a batch that
   raises over several MUXes is retried MUX by MUX, so only a broken MUX fails.
2. ``bringup_mux`` (``execution_mode="parallel_by_mux"``) runs
   CheckAdaptiveChevron, one worker process per MUX as in Bring-up v2, with its
   ``multiplex_qubits`` setting. It runs on every target MUX: a MUX that failed
   ``bringup_batch`` does not stop the others.

A task moves from ``bringup_mux`` to ``bringup_batch`` once its ``batch_run``
measures several MUXes together; ``parallel_batch`` rejects any task without
batch execution before any hardware work.

Pair it with the worker settings in ``.env.example``
(``QDASH_MAX_PARALLEL_WORKERS``, ``QDASH_SKIP_FIGURE_PNG_EXPORT``,
``QDASH_DASK_WORKER_MEMORY_LIMIT``, ``QDASH_MONGO_MAX_POOL_SIZE``) when scaling up.

Example:
    bringupv3(
        username="alice",
        chip_id="144Q",
        mux_ids=[6, 8, 9, 10, 15, 16, 21, 22, 27],
        max_parallel_workers=3,
    )
"""

from typing import Any

from qdash.calibration import (
    BringUp,
    ConfigureAll,
    MuxTargets,
    TaskCall,
    sweep,
)
from qdash.workflow import CalibrationSession, calibration_flow, resolve_calib_context

# Each call keeps its task-specific acquisition settings, so the shared defaults
# do not replace the values selected for bring-up measurements.

# Tasks whose batch_run measures several MUXes together (bringup_batch).
BRINGUPV3_BATCH_TASKS: list[TaskCall] = [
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
    # driven, and a chunk's MUXes share that initial sweep, one local MUX slot
    # at a time; the retries then run per MUX. Without it, each qubit x
    # candidate pair is measured on its own, MUX after MUX.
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
            # pair at a time, and the same pair of every MUX in a chunk at once;
            # recovery retries rerun only the failing qubit. Set to False (or
            # comment out) to measure one qubit at a time, MUX after MUX.
            "multiplex_qubits": True,
        },
    ),
    TaskCall(
        name="CheckControlAmplitude",
        run={
            "shots": 8192,
            # Experimental: scan the qubits of each MUX together, a readout-band
            # pair at a time, and the same pair of every MUX in a chunk at once;
            # each retry round rescans the qubits not yet accepted across every
            # MUX together. Set to False (or comment out) to measure one qubit at
            # a time, MUX after MUX.
            "multiplex_qubits": True,
        },
    ),
]

# The remaining bring-up task, one worker process per MUX (bringup_mux).
BRINGUPV3_MUX_TASKS: list[TaskCall] = [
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


# Every bring-up call in run order: the Bring-up v2 task list.
BRINGUPV3_TASKS: list[TaskCall] = [*BRINGUPV3_BATCH_TASKS, *BRINGUPV3_MUX_TASKS]


@calibration_flow(session_name="Bring-up v3")
def bringupv3(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    max_parallel_workers: int | None = None,
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Two-step bring-up: batched bring-up tasks, then per-MUX adaptive Chevron.

    Experimental: do not use in production. Use the standard Bring-up template for
    production calibrations.

    After ConfigureAll, ``bringup_batch`` runs CheckResonatorSpectroscopy,
    CheckResonatorQubitMapping, CheckQubitSpectroscopy and CheckControlAmplitude
    with ``execution_mode="parallel_batch"``: MUXes that share a box stay in one
    worker process, and each process measures its MUXes together.
    ``bringup_mux`` then runs CheckAdaptiveChevron with
    ``execution_mode="parallel_by_mux"`` on every target MUX, so a MUX that failed
    the first step does not stop the others.
    Tasks move to ``bringup_batch`` as they gain a multi-MUX ``batch_run``.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate (required)
        exclude_qids: Qubit IDs to exclude
        qids: Not used (for UI compatibility)
        max_parallel_workers: The most worker processes ``bringup_batch`` packs its
            box-atomic MUX chunks into. ``None`` (default) uses the server's
            ``QDASH_MAX_PARALLEL_WORKERS``, which also caps a larger value. On a
            9-MUX QuEL-3 setup with 7 boxes, ``7`` runs one process per box, ``3``
            runs three processes of three MUXes, and ``1`` sweeps all nine MUXes
            in one process.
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
            step_id="bringup_batch",
            execution_mode="parallel_batch",
            max_parallel_workers=max_parallel_workers,
            tasks=BRINGUPV3_BATCH_TASKS,
        ),
        BringUp(
            step_id="bringup_mux",
            execution_mode="parallel_by_mux",
            tasks=BRINGUPV3_MUX_TASKS,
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
