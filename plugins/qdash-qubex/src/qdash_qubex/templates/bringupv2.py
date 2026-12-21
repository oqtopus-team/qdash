"""Bring-up v2 (Experimental): multiplexed MUX-level bring-up with resonator-to-qubit mapping.

Experimental: do not use in production. Use the standard Bring-up template for
production calibrations.

This template runs ConfigureAll for the selected MUXes, then the Bring-up tasks
with CheckResonatorQubitMapping after resonator spectroscopy. ConfigureAll
deploys the target instruments the bring-up tasks drive. Resonator spectroscopy
assigns resonators to qubits from an assumed frequency order; the mapping task
then drives every qubit of the MUX at a few drive powers while reading out the
resonator candidates, and writes only the readout settings it verifies,
together with the qubit frequency window that narrows CheckQubitSpectroscopy.
MUX-level tasks run once per MUX, not per qubit.

CheckResonatorQubitMapping runs with ``multiplex_readout=True``. Instead of
reading out one resonator candidate per measurement, it groups the MUX's
candidates by readout band (each group spans at most ``max_readout_span_ghz``,
by default 0.375 GHz on QuEL-1 and 0.95 GHz on QuEL-3) and reads out every
candidate of a group at once while it drives a qubit. The grouping uses only the candidate frequencies, so it
works for any chip regardless of resonator order: on QuEL-1 a MUX whose
resonators span 326 MHz is read out in one group, one spanning 526 MHz in two;
on QuEL-3 both fit in one group. A qubit whose mapping stays ambiguous keeps
its provisional readout settings from resonator spectroscopy and completes with
a warning (``continue_on_ambiguous``), so the later tasks still run for it.

CheckQubitSpectroscopy, CheckControlAmplitude and CheckAdaptiveChevron run
with ``multiplex_qubits=True``. The step then runs the qubits of each MUX call
by call, and each of these calls measures the MUX's remaining qubits in one
batch: qubits in diagonal MUX slots whose readout frequencies fit in one
readout band are measured together, others one at a time. The two CW scans
step every qubit of a pair through its drive sweep at once, one measurement per
step, and scan a pair whose drive sweeps share a control port one qubit at a
time. Each qubit keeps its own inputs, frequency window and sweep, and
drive-power retries of CheckControlAmplitude and CheckAdaptiveChevron rerun
only the qubits not yet accepted.

The multiplexed measurements go through temporary QDash-side shims
(``sweep``, ``cw``, and ``chevron`` in
``qdash_qubex.tasks._multiplexed``) built on lower-level Qubex APIs until native
multi-readout sweeps are upstreamed into Qubex. To measure a task one at a
time instead, set its ``multiplex_readout`` or ``multiplex_qubits`` value in
``BRINGUPV2_TASKS`` to ``False``.

Example:
    bringupv2(
        username="alice",
        chip_id="16Q",
        mux_ids=[0, 1, 2, 3],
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
BRINGUPV2_TASKS: list[TaskCall] = [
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


@calibration_flow(session_name="Bring-up v2")
def bringupv2(
    username: str,
    chip_id: str,
    mux_ids: list[int] | None = None,
    exclude_qids: list[str] | None = None,
    qids: list[str] | None = None,
    execution_mode: OneQubitExecutionMode = "parallel_by_mux",
    tags: list[str] | None = None,
    flow_name: str | None = None,
    project_id: str | None = None,
) -> Any:
    """Multiplexed bring-up calibration with resonator-to-qubit mapping (Experimental).

    Experimental: do not use in production. Use the standard Bring-up template for
    production calibrations.

    This flow first runs ConfigureAll for the selected MUXes, then MUX-level tasks
    (CheckResonatorSpectroscopy and CheckResonatorQubitMapping) that characterize
    the entire MUX unit, then the per-qubit spectroscopy and Chevron tasks.
    MUX-level tasks are executed only for the representative qubit (local slot 0)
    of each MUX. CheckResonatorQubitMapping reads out each readout-band group of
    resonator candidates at once, and CheckQubitSpectroscopy,
    CheckControlAmplitude and CheckAdaptiveChevron measure each readout-band pair
    of a MUX's qubits at once, through temporary QDash-side shims pending native
    multi-readout sweeps in Qubex. Set ``multiplex_readout`` or
    ``multiplex_qubits`` to ``False`` in ``BRINGUPV2_TASKS`` to measure that task
    one at a time.

    Args:
        username: User name (from UI)
        chip_id: Chip ID (from UI)
        mux_ids: MUX IDs to calibrate (required)
        exclude_qids: Qubit IDs to exclude
        qids: Not used (for UI compatibility)
        execution_mode: How the one-qubit targets run (default: "parallel_by_mux"):
            - "parallel_by_mux": MUXes run in parallel within the scheduler's hardware
              stages; the qubits of one MUX run one after another, call by call
              when a task multiplexes qubits, so that call measures them together
            - "parallel_by_round": the scheduler forms rounds of qubits from different
              MUXes; the next round starts after every qubit of the round has run
              all of its tasks; each qubit runs alone, so no task multiplexes qubits
            - "sequential": one MUX at a time, its qubits run as in "parallel_by_mux"
            "simultaneous_spectroscopy" is accepted by the type but cannot run this
            task list: CheckResonatorSpectroscopy and CheckResonatorQubitMapping
            are MUX-level, which that mode rejects, so the step is rejected before
            any hardware work.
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
            tasks=BRINGUPV2_TASKS,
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
