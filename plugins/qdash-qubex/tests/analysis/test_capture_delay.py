import numpy as np
import pytest

from qdash_qubex.analysis.capture_delay import (
    QUEL3_RESOLUTION_NS,
    EdgeResult,
    SelectionReport,
    Waveform,
    analyze_waveform,
    analyze_waveforms,
    finalize_delay,
    select_delay,
    split_total_delay,
    total_delay_ns,
)

SAMPLING_NS = 8.0
SAMPLES = 192
DURATION_NS = 1024.0
CENTER_NS = SAMPLES * SAMPLING_NS / 2


def _capture_at(
    total_ns: float,
    *,
    arrival_ns: float,
    target: str = "Q00",
    sampling_ns: float = SAMPLING_NS,
    samples: int = SAMPLES,
) -> Waveform:
    """Return a noisy rectangular pulse arriving ``arrival_ns`` after the trigger."""
    rng = np.random.default_rng(round(total_ns * 10))
    time = np.arange(samples) * sampling_ns
    start = arrival_ns - total_ns
    envelope = 0.5 * (np.tanh((time - start) / 6) - np.tanh((time - start - DURATION_NS) / 6))
    noise = rng.normal(size=samples) + 1j * rng.normal(size=samples)
    iq = envelope * (0.3 + 0.4j) + 0.005 * noise
    return Waveform(0, target, total_ns, time, iq, DURATION_NS)


def _capture(delay: int, word: int, *, arrival_ns: float, target: str = "Q00") -> Waveform:
    return _capture_at(total_delay_ns(delay, word), arrival_ns=arrival_ns, target=target)


def _calibrate(arrival_ns: float):
    targets = ("Q00", "Q01")
    coarse = analyze_waveforms(
        [_capture(d, 0, arrival_ns=arrival_ns, target=t) for d in range(19) for t in targets]
    )
    coarse_selection = select_delay(coarse, mux=0, center=CENTER_NS)
    assert coarse_selection.selected_total_ns is not None
    delay, _ = split_total_delay(coarse_selection.selected_total_ns)
    fine = analyze_waveforms(
        [
            _capture(delay, w, arrival_ns=arrival_ns, target=t)
            for w in (0, 4, 8, 12)
            for t in targets
        ]
    )
    fine_selection = select_delay(fine, mux=0, center=CENTER_NS)
    assert fine_selection.selected_total_ns is not None
    verification = analyze_waveforms(
        [
            _capture_at(fine_selection.selected_total_ns, arrival_ns=arrival_ns, target=t)
            for t in targets
        ]
    )
    return finalize_delay(verification, fine_selection, center=CENTER_NS)


def test_split_total_delay_uses_block_and_word_units():
    assert split_total_delay(total_delay_ns(9, 4)) == (9, 4)
    assert split_total_delay(1184.0) == (9, 4)


def test_analyze_waveform_detects_both_edges():
    result = analyze_waveform(_capture(9, 0, arrival_ns=1400.0), snr_threshold=5.0, smoothing=5)

    assert result.success
    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(1400.0 - 9 * 128, abs=2)
    assert result.fall_ns == pytest.approx(1400.0 - 9 * 128 + DURATION_NS, abs=2)


def test_analyze_waveform_reports_flat_capture():
    result = analyze_waveform(_capture(0, 0, arrival_ns=5000.0), snr_threshold=5.0, smoothing=5)

    assert not result.success
    assert result.reason == "low_contrast"


@pytest.mark.parametrize(
    ("arrival_ns", "expected"),
    [(1400.0, (9, 0)), (1430.0, (9, 4))],
)
def test_pipeline_centers_pulse_on_32ns_grid(arrival_ns, expected):
    final = _calibrate(arrival_ns)

    assert final.reason == "ready"
    assert final.final_total_ns is not None
    assert split_total_delay(final.final_total_ns) == expected
    assert final.predicted_pre_margin_ns is not None
    assert final.predicted_pre_margin_ns >= 32
    assert final.predicted_post_margin_ns is not None
    assert final.predicted_post_margin_ns >= 32
    assert final.predicted_midpoint_ns == pytest.approx(CENTER_NS, abs=16)


def test_select_delay_requires_two_delays_per_target():
    single = analyze_waveforms([_capture(9, 0, arrival_ns=1400.0)])

    selection = select_delay(single, mux=0, center=CENTER_NS)

    assert selection.selected_total_ns is None
    assert selection.reason == "insufficient_support"


def test_select_delay_reports_pulse_longer_than_window():
    time = np.arange(SAMPLES) * SAMPLING_NS
    waveforms = [
        Waveform(0, "Q00", d * 128.0, time, np.full(SAMPLES, 0.5 + 0j), 4096.0) for d in range(3)
    ]

    selection = select_delay(analyze_waveforms(waveforms), mux=0, center=CENTER_NS)

    assert selection.selected_total_ns is None


def test_quel3_pipeline_selects_on_the_readout_sampling_grid():
    arrival_ns, sampling_ns, samples = 1430.0, 0.8, 1920
    center = samples * sampling_ns / 2

    def capture(total_ns: float) -> Waveform:
        return _capture_at(
            total_ns, arrival_ns=arrival_ns, sampling_ns=sampling_ns, samples=samples
        )

    coarse = analyze_waveforms([capture(float(total)) for total in range(0, 2432, 128)])
    selection = select_delay(coarse, mux=0, center=center, resolution_ns=QUEL3_RESOLUTION_NS)
    assert selection.selected_total_ns is not None
    verification = analyze_waveforms([capture(selection.selected_total_ns)])
    final = finalize_delay(
        verification, selection, center=center, resolution_ns=QUEL3_RESOLUTION_NS
    )

    assert final.reason == "ready"
    assert final.final_total_ns is not None
    steps = final.final_total_ns / QUEL3_RESOLUTION_NS
    assert steps == pytest.approx(round(steps), abs=1e-6)
    # The pulse midpoint lands on the window center within one grid step.
    midpoint = arrival_ns - final.final_total_ns + DURATION_NS / 2
    assert midpoint == pytest.approx(center, abs=QUEL3_RESOLUTION_NS)


def test_long_pulse_in_narrow_1152ns_quel1_window_calibrates_cleanly():
    """A 1024 ns pulse in a 144-sample (1152 ns) window leaves only ~11% baseline."""
    samples = 144
    center = samples * SAMPLING_NS / 2
    arrival_ns = 1165.0  # centered near delay=8, word=12 (1120 ns)

    def capture(delay: int, word: int) -> Waveform:
        return _capture_at(
            total_delay_ns(delay, word),
            arrival_ns=arrival_ns,
            target="Q48",
            samples=samples,
        )

    coarse = analyze_waveforms([capture(d, 0) for d in range(19)])
    coarse_selection = select_delay(coarse, mux=0, center=center)
    assert coarse_selection.selected_total_ns is not None
    delay, _ = split_total_delay(coarse_selection.selected_total_ns)

    fine = analyze_waveforms([capture(delay, w) for w in (0, 4, 8, 12)])
    fine_selection = select_delay(fine, mux=0, center=center)
    assert fine_selection.selected_total_ns is not None

    verification = analyze_waveforms(
        [
            _capture_at(
                fine_selection.selected_total_ns,
                arrival_ns=arrival_ns,
                target="Q48",
                samples=samples,
            )
        ]
    )
    final = finalize_delay(verification, fine_selection, center=center)

    assert final.reason == "ready"
    assert final.final_total_ns is not None
    assert final.predicted_pre_margin_ns is not None
    assert final.predicted_pre_margin_ns >= 32
    assert final.predicted_post_margin_ns is not None
    assert final.predicted_post_margin_ns >= 32


def test_select_delay_uses_observed_duration_when_ringdown_broadens_pulse():
    """Observed rise-to-fall width avoids picking a delay that clips a broadened fall."""
    samples = 144
    center = samples * SAMPLING_NS / 2
    arrival_ns = 1165.0
    effective_duration_ns = 1044.0  # nominal 1024 ns + ~20 ns ring-down

    def broadened(delay: int, word: int) -> Waveform:
        total = total_delay_ns(delay, word)
        rng = np.random.default_rng(round(total * 10))
        time = np.arange(samples) * SAMPLING_NS
        start = arrival_ns - total
        envelope = 0.5 * (
            np.tanh((time - start) / 6) - np.tanh((time - start - effective_duration_ns) / 6)
        )
        noise = rng.normal(size=samples) + 1j * rng.normal(size=samples)
        return Waveform(0, "Q48", total, time, envelope * (0.2 + 0j) + 0.002 * noise, DURATION_NS)

    fine = analyze_waveforms([broadened(8, w) for w in (0, 4, 8, 12)])
    selection = select_delay(fine, mux=0, center=center)

    assert selection.selected_total_ns == total_delay_ns(8, 12)
    verification = analyze_waveforms([broadened(8, 12)])
    final = finalize_delay(verification, selection, center=center)
    assert final.reason == "ready"
    assert final.final_total_ns == total_delay_ns(8, 12)


def test_analyze_waveform_handles_phase_rotation_during_pulse():
    """Dispersive phase rotation across the pulse must not reject valid amplitude edges."""
    rng = np.random.default_rng(7)
    time = np.arange(SAMPLES) * SAMPLING_NS
    start = 1400.0 - total_delay_ns(9, 0)
    envelope = 0.5 * (np.tanh((time - start) / 6) - np.tanh((time - start - DURATION_NS) / 6))
    # Rotate complex phase by 2*pi across the pulse (e.g. off-resonant filter dispersion).
    phase = 2 * np.pi * (time - start) / DURATION_NS
    noise = rng.normal(size=SAMPLES) + 1j * rng.normal(size=SAMPLES)
    iq = envelope * 0.3 * np.exp(1j * phase) + 0.005 * noise
    wf = Waveform(0, "Q48", total_delay_ns(9, 0), time, iq, DURATION_NS)

    result = analyze_waveform(wf, snr_threshold=5.0, smoothing=5)

    assert result.success
    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(start, abs=2)
    assert result.fall_ns == pytest.approx(start + DURATION_NS, abs=2)


def test_analyze_waveform_fits_falling_edge_with_slow_ringdown_near_window_end():
    """Slow ring-down pushing the 50% crossing to sample n-4 must still fit fall_ns."""
    samples = 144
    time = np.arange(samples) * SAMPLING_NS
    # Rising edge at 45 ns; falling edge begins at 1060 ns with an exponential
    # ring-down tail so the smoothed 50% crossing sits around sample 140 (n - 4).
    amp = np.where(time < 45.0, 0.002, 0.20)
    tail = time >= 1060.0
    amp = np.where(tail, 0.20 * np.exp(-(time - 1060.0) / 70.0), amp)
    wf = Waveform(12, "Q48", total_delay_ns(8, 12), time, amp.astype(complex), DURATION_NS)

    result = analyze_waveform(wf, snr_threshold=5.0, smoothing=5)

    assert result.success
    assert result.edge_kind == "both"
    assert result.rise_ns is not None
    assert result.fall_ns is not None
    assert result.time_stop_ns - result.fall_ns >= 32.0


QUEL1_SAMPLES = 144
QUEL1_CENTER_NS = QUEL1_SAMPLES * SAMPLING_NS / 2


def _dispersive_capture(total_ns: float, *, arrival_ns: float) -> Waveform:
    """Return a readout pulse filtered by a nearby resonator notch.

    The leading edge overshoots to ~3x the plateau, interferes down through an
    ~80 ns dip below half height, then settles. The trailing edge overshoots
    again and rings down for ~45 ns, broadening the pulse beyond 1024 ns.
    """
    rng = np.random.default_rng(round(total_ns * 10))
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    plateau = 0.064
    x = np.maximum(time - (arrival_ns - total_ns), 0.0)
    leading = np.abs(
        (1 - np.exp(-x / 8)) * (plateau * (1 - np.exp(-x / 50)) - 0.3 * np.exp(-x / 70))
    )
    y = np.maximum(x - DURATION_NS, 0.0)
    trailing = (plateau + 0.11 * (1 - np.exp(-y / 8))) * np.exp(-y / 28)
    amplitude = np.where(x <= 0, 0.0, np.where(x < DURATION_NS, leading, trailing))
    noise = rng.normal(size=QUEL1_SAMPLES) + 1j * rng.normal(size=QUEL1_SAMPLES)
    iq = amplitude * np.exp(0.3j) + 0.001 * noise
    return Waveform(4, "Q16", total_ns, time, iq, DURATION_NS)


def test_analyze_waveform_merges_transient_dip_and_ignores_overshoots():
    total = total_delay_ns(8, 8)
    result = analyze_waveform(
        _dispersive_capture(total, arrival_ns=1132.0), snr_threshold=5.0, smoothing=5
    )

    assert result.reason == "ok"
    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(1132.0 - total, abs=4)
    # The trailing ring-down drops below half height ~45 ns after the drive ends.
    assert result.fall_ns == pytest.approx(1132.0 - total + DURATION_NS + 45, abs=8)


@pytest.mark.parametrize("arrival_ns", [1066.0, 1138.0, 1186.0])
def test_pipeline_calibrates_pulse_with_transient_dip_and_ringdown(arrival_ns):
    """Coarse, word and verification sweeps survive overshoots and the dip."""
    coarse = analyze_waveforms(
        [_dispersive_capture(total_delay_ns(d, 0), arrival_ns=arrival_ns) for d in range(19)]
    )
    coarse_selection = select_delay(coarse, mux=4, center=QUEL1_CENTER_NS)
    assert coarse_selection.selected_total_ns is not None
    delay, _ = split_total_delay(coarse_selection.selected_total_ns)
    fine = analyze_waveforms(
        [
            _dispersive_capture(total_delay_ns(delay, w), arrival_ns=arrival_ns)
            for w in (0, 4, 8, 12)
        ]
    )
    fine_selection = select_delay(fine, mux=4, center=QUEL1_CENTER_NS)
    assert fine_selection.selected_total_ns is not None
    verification = analyze_waveforms(
        [_dispersive_capture(fine_selection.selected_total_ns, arrival_ns=arrival_ns)]
    )

    final = finalize_delay(verification, fine_selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.final_total_ns is not None
    pre, post = final.predicted_pre_margin_ns, final.predicted_post_margin_ns
    assert pre is not None
    assert post is not None
    assert min(pre, post) >= 16
    # The pulse sits within half a 32 ns grid step of the window center.
    assert final.predicted_midpoint_ns == pytest.approx(QUEL1_CENTER_NS, abs=16)


def test_pipeline_selects_8_8_for_broadened_pulse_straddling_the_grid():
    arrival_ns = 1138.0
    fine = analyze_waveforms(
        [_dispersive_capture(total_delay_ns(8, w), arrival_ns=arrival_ns) for w in (0, 4, 8, 12)]
    )
    selection = select_delay(fine, mux=4, center=QUEL1_CENTER_NS)
    assert selection.selected_total_ns == total_delay_ns(8, 8)
    verification = analyze_waveforms([_dispersive_capture(total_delay_ns(8, 8), arrival_ns=1138.0)])

    final = finalize_delay(verification, selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.final_total_ns == total_delay_ns(8, 8)
    assert final.predicted_post_margin_ns is not None
    assert 16 <= final.predicted_post_margin_ns < 32


def _pulses(segments: list[tuple[float, float]], *, duration_ns: float) -> Waveform:
    rng = np.random.default_rng(3)
    time = np.arange(SAMPLES) * SAMPLING_NS
    envelope = sum(
        0.5 * (np.tanh((time - start) / 6) - np.tanh((time - stop) / 6)) for start, stop in segments
    )
    noise = rng.normal(size=SAMPLES) + 1j * rng.normal(size=SAMPLES)
    return Waveform(0, "Q00", 0.0, time, envelope * 0.3 + 0.005 * noise, duration_ns)


@pytest.mark.parametrize(
    ("segments", "duration_ns"),
    [
        # The 400 ns gap is far longer than any transient dip.
        ([(100.0, 500.0), (900.0, 1300.0)], 400.0),
        # The 96 ns gap is dip-sized, but the combined span exceeds the readout.
        ([(16.0, 716.0), (812.0, 1500.0)], 700.0),
    ],
)
def test_analyze_waveform_keeps_rejecting_separate_pulses(segments, duration_ns):
    result = analyze_waveform(
        _pulses(segments, duration_ns=duration_ns), snr_threshold=5.0, smoothing=5
    )

    assert not result.success
    assert result.reason == "multiple_pulses"


def _verified(
    arrival_ns: float,
    departure_ns: float,
    *,
    selected: float = total_delay_ns(8, 8),
    sampling_ns: float = SAMPLING_NS,
    samples: int = QUEL1_SAMPLES,
) -> tuple[list[EdgeResult], SelectionReport]:
    """Return a verified capture at ``selected`` of a pulse between the given trigger times."""
    time = np.arange(samples) * sampling_ns
    waveform = Waveform(4, "Q16", selected, time, np.zeros(samples, complex), DURATION_NS)
    result = EdgeResult(
        waveform,
        success=True,
        rise_ns=arrival_ns - selected,
        fall_ns=departure_ns - selected,
        edge_kind="both",
        reason="ok",
    )
    selection = SelectionReport(
        mux=4,
        reason="selected",
        center_ns=waveform.window_center_ns,
        selected_total_ns=selected,
        supporting_targets=("Q16",),
    )
    return [result], selection


def test_finalize_delay_maximizes_minimum_margin_when_grid_cannot_keep_32ns():
    # Arrival 1141.5 ns and departure 2211.5 ns: no 32 ns grid point keeps
    # 32 ns on both sides. 8/8 leaves (53.5, 20.5) ns and 8/12 leaves
    # (21.5, 52.5) ns, so 8/12 wins even though 8/8 is closer to the center.
    results, selection = _verified(1141.5, 2211.5)

    final = finalize_delay(results, selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.final_total_ns == total_delay_ns(8, 12)
    assert final.predicted_pre_margin_ns == pytest.approx(21.5)
    assert final.predicted_post_margin_ns == pytest.approx(52.5)


def test_finalize_delay_rejects_pulse_below_relaxed_margin():
    # A 1110 ns pulse centered between grid points leaves at most 1 ns on one side.
    results, selection = _verified(1121.0, 2231.0)

    final = finalize_delay(results, selection, center=QUEL1_CENTER_NS)

    assert final.reason == "pulse_does_not_fit"
    assert final.final_total_ns is None


# QuEL-1 windows end at 1144 ns (144 x 8 ns); QuEL-3 at 1151.2 ns (1440 x 0.8 ns).
@pytest.mark.parametrize(
    ("resolution_ns", "sampling_ns", "samples", "rise_ns", "fall_ns", "reason"),
    [
        # 24 ns >= 16 ns relaxed margin, although no delay >= 0 keeps 32 ns.
        (32.0, 8.0, 144, 24.0, 1048.0, "ready"),
        (32.0, 8.0, 144, 12.0, 1048.0, "insufficient_pre_margin"),
        # 31.8 ns >= 31.6 ns relaxed margin on the 0.8 ns grid.
        (QUEL3_RESOLUTION_NS, QUEL3_RESOLUTION_NS, 1440, 31.8, 1080.0, "ready"),
        (QUEL3_RESOLUTION_NS, QUEL3_RESOLUTION_NS, 1440, 31.4, 1080.0, "insufficient_pre_margin"),
    ],
)
def test_finalize_delay_applies_relaxed_margin_at_zero_delay(
    resolution_ns, sampling_ns, samples, rise_ns, fall_ns, reason
):
    results, selection = _verified(
        rise_ns, fall_ns, selected=0.0, sampling_ns=sampling_ns, samples=samples
    )

    final = finalize_delay(
        results, selection, center=selection.center_ns, resolution_ns=resolution_ns
    )

    assert final.reason == reason
    if reason == "ready":
        assert final.final_total_ns == 0.0
        assert final.predicted_pre_margin_ns == pytest.approx(rise_ns)
    else:
        assert final.final_total_ns is None


@pytest.mark.parametrize(("noise_std", "tolerance_ns"), [(0.0, 2.0), (0.03, 16.0)])
def test_analyze_waveform_keeps_both_edges_of_smooth_slow_ramp_pulse(noise_std, tolerance_ns):
    """A slow ramp shortens the 50% run without any overshoot or transient dip.

    Single noisy samples above the plateau must not be mistaken for an overshoot.
    """
    rng = np.random.default_rng(17)
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    amplitude = 0.5 * (np.tanh((time - 64) / 100) - np.tanh((time - 1088) / 100))
    noise = rng.normal(size=QUEL1_SAMPLES) + 1j * rng.normal(size=QUEL1_SAMPLES)
    waveform = Waveform(0, "Q00", 0.0, time, amplitude + noise_std * noise, DURATION_NS)

    result = analyze_waveform(waveform, snr_threshold=5.0, smoothing=5)

    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(64.0, abs=tolerance_ns)
    assert result.fall_ns == pytest.approx(1088.0, abs=tolerance_ns)


def test_analyze_waveform_ignores_dip_when_window_closes_inside_it():
    # The window ends 140 ns after arrival, inside the dip after the overshoot.
    result = analyze_waveform(
        _dispersive_capture(128.0, arrival_ns=1132.0), snr_threshold=5.0, smoothing=5
    )

    assert result.edge_kind == "rising_only"
    assert result.rise_ns == pytest.approx(1132.0 - 128.0, abs=4)
    assert result.fall_ns is None


def test_analyze_waveform_ignores_recovery_when_window_opens_inside_dip():
    # The window opens 116 ns after arrival, inside the dip after the overshoot.
    total = 1248.0
    result = analyze_waveform(
        _dispersive_capture(total, arrival_ns=1132.0), snr_threshold=5.0, smoothing=5
    )

    assert result.edge_kind == "falling_only"
    assert result.rise_ns is None
    assert result.fall_ns == pytest.approx(1132.0 - total + DURATION_NS + 45, abs=8)


def _lobed_capture(total_ns: float, *, arrival_ns: float) -> Waveform:
    """Return a pulse whose leading lobe stays below the settled plateau.

    The lobe peaks at ~0.26, dips to ~0.04 about 60 ns after arrival, then
    settles slowly to 0.31. Once the plateau is in view, the 50% threshold
    rises enough that the lobe spans fewer than ``guard`` smoothed samples.
    """
    rng = np.random.default_rng(round(total_ns * 10))
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    x = time - (arrival_ns - total_ns)
    lobe = 0.26 * np.exp(-(((x - 24) / 20) ** 2))
    settle = 0.31 * (1 - np.exp(-np.maximum(x - 52, 0) / 70))
    fall = 0.5 * (1 - np.tanh((x - DURATION_NS - 40) / 8))
    amplitude = np.where(x < -40, 0.0, lobe + settle) * fall
    noise = rng.normal(size=QUEL1_SAMPLES) + 1j * rng.normal(size=QUEL1_SAMPLES)
    return Waveform(8, "Q32", total_ns, time, amplitude * np.exp(1j) + 0.002 * noise, DURATION_NS)


def test_coarse_sweep_keeps_leading_lobe_narrower_than_guard():
    arrival_ns = 1120.0
    coarse = analyze_waveforms(
        [_lobed_capture(total_delay_ns(d, 0), arrival_ns=arrival_ns) for d in range(19)]
    )

    arrivals = [
        result.waveform.total_delay_ns + result.rise_ns
        for result in coarse[1:9]
        if result.rise_ns is not None
    ]
    assert len(arrivals) == 8
    # The dip recovery would read ~80 ns late; every capture keeps the lobe edge.
    assert arrivals == pytest.approx([arrival_ns] * 8, abs=8)
    selection = select_delay(coarse, mux=8, center=QUEL1_CENTER_NS)
    assert selection.reason == "selected"
    assert selection.selected_total_ns == total_delay_ns(8, 8)


LOBE_ARRIVAL_NS = 1191.0
# The drive ends ~998 ns after the lobe onset.
LOBE_DEPARTURE_NS = LOBE_ARRIVAL_NS + 998.0


def _sub_threshold_lobe_capture(
    total_ns: float, *, lobe: float, arrival_ns: float = LOBE_ARRIVAL_NS
) -> Waveform:
    """Return a pulse whose leading lobe peaks near half the plateau before a dip.

    The raw lobe reaches ``lobe`` (0.08-0.10 against a ~0.17 plateau) for
    ~50 ns, drops into a dip, then the plateau rises ~76 ns after the lobe
    onset with an overshoot. The 5-sample average puts the lobe just below or
    just above the 50% threshold depending on noise and the capture delay.
    """
    rng = np.random.default_rng(round(total_ns * 10))
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    x = time - (arrival_ns - total_ns)
    leading = lobe * 0.5 * (1 + np.tanh(x / 8)) * 0.5 * (1 - np.tanh((x - 52) / 10))
    overshoot = 0.05 * np.exp(-np.maximum(x - 76, 0) / 40)
    plateau = 0.5 * (1 + np.tanh((x - 76) / 8)) * (0.17 + overshoot)
    amplitude = (leading + plateau) * 0.5 * (1 - np.tanh((x - 998) / 8))
    noise = rng.normal(size=QUEL1_SAMPLES) + 1j * rng.normal(size=QUEL1_SAMPLES)
    return Waveform(4, "Q16", total_ns, time, amplitude * np.exp(0.7j) + 0.002 * noise, DURATION_NS)


@pytest.mark.parametrize("lobe", [0.08, 0.09, 0.095])
def test_pipeline_keeps_sub_threshold_leading_lobe_onset_in_every_capture(lobe):
    """Arrivals stay on the lobe onset instead of alternating with the dip recovery.

    Fitting the dip recovery (~75 ns late) in some captures and the lobe onset
    in others splits the arrivals into two clusters and the selection conflicts.
    """
    coarse = analyze_waveforms(
        [_sub_threshold_lobe_capture(total_delay_ns(d, 0), lobe=lobe) for d in range(19)]
    )
    arrivals = [
        result.waveform.total_delay_ns + result.rise_ns
        for result in coarse
        if result.rise_ns is not None
    ]
    assert len(arrivals) >= 6
    assert arrivals == pytest.approx([LOBE_ARRIVAL_NS] * len(arrivals), abs=8)
    coarse_selection = select_delay(coarse, mux=4, center=QUEL1_CENTER_NS)
    assert coarse_selection.reason == "selected"
    assert coarse_selection.selected_total_ns is not None
    delay, _ = split_total_delay(coarse_selection.selected_total_ns)

    fine = analyze_waveforms(
        [_sub_threshold_lobe_capture(total_delay_ns(delay, w), lobe=lobe) for w in (0, 4, 8, 12)]
    )
    assert all(result.rise_ns is not None for result in fine)
    fine_arrivals = [
        result.waveform.total_delay_ns + result.rise_ns
        for result in fine
        if result.rise_ns is not None
    ]
    assert fine_arrivals == pytest.approx([LOBE_ARRIVAL_NS] * 4, abs=8)
    fine_selection = select_delay(fine, mux=4, center=QUEL1_CENTER_NS)
    assert fine_selection.reason == "selected"
    assert fine_selection.selected_total_ns == total_delay_ns(8, 12)

    verification = analyze_waveforms(
        [_sub_threshold_lobe_capture(total_delay_ns(8, 12), lobe=lobe)]
    )
    final = finalize_delay(verification, fine_selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.final_total_ns == total_delay_ns(8, 12)
    assert final.predicted_pre_margin_ns is not None
    assert final.predicted_pre_margin_ns >= 32
    assert final.predicted_post_margin_ns is not None
    assert final.predicted_post_margin_ns >= 32


@pytest.mark.parametrize("total_ns", [1184.0, 1200.0, 1216.0, 1224.0])
def test_analyze_waveform_ignores_recovery_when_window_opens_inside_sub_threshold_lobe(
    total_ns,
):
    result = analyze_waveform(
        _sub_threshold_lobe_capture(total_ns, lobe=0.085), snr_threshold=5.0, smoothing=5
    )

    assert result.edge_kind == "falling_only"
    assert result.rise_ns is None
    assert result.fall_ns == pytest.approx(LOBE_DEPARTURE_NS - total_ns, abs=8)


def test_analyze_waveform_fits_gradual_tail_of_pulse_on_at_window_start():
    """A pulse already on at the window start keeps its whole tail in the fall fit."""
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    amplitude = 0.5 * (1 - np.tanh((time - 120) / 80))
    waveform = Waveform(0, "Q00", 0.0, time, amplitude.astype(complex), DURATION_NS)

    result = analyze_waveform(waveform, snr_threshold=5.0, smoothing=5)

    assert result.reason == "ok"
    assert result.edge_kind == "falling_only"
    assert result.rise_ns is None
    assert result.fall_ns is not None
    # The coarse 50% crossing sits at 168 ns; the fit must stay within tolerance.
    assert abs(result.fall_ns - 168.0) <= 40.0


def test_analyze_waveform_ignores_short_glitch_ahead_of_pulse():
    waveform = _capture(9, 0, arrival_ns=1400.0)
    iq = waveform.iq.copy()
    # Two raw samples ~80 ns before the edge rise above a quarter of the
    # contrast, but stay below half height after smoothing: too brief for a lobe.
    iq[20:22] += np.array([0.3, 0.35])
    glitched = Waveform(0, "Q00", waveform.total_delay_ns, waveform.time_ns, iq, DURATION_NS)

    result = analyze_waveform(glitched, snr_threshold=5.0, smoothing=5)

    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(1400.0 - 9 * 128, abs=2)
    assert result.fall_ns == pytest.approx(1400.0 - 9 * 128 + DURATION_NS, abs=2)


def test_analyze_waveform_ignores_isolated_short_glitch():
    waveform = _capture(9, 0, arrival_ns=1200.0)
    iq = waveform.iq.copy()
    # The 5-sample average keeps this above half height for 4 samples (< guard),
    # ~300 ns past the falling edge.
    iq[171:173] += np.array([0.6, 0.7])
    glitched = Waveform(0, "Q00", waveform.total_delay_ns, waveform.time_ns, iq, DURATION_NS)

    result = analyze_waveform(glitched, snr_threshold=5.0, smoothing=5)

    assert result.reason == "ok"
    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(1200.0 - 9 * 128, abs=2)
    assert result.fall_ns == pytest.approx(1200.0 - 9 * 128 + DURATION_NS, abs=2)


@pytest.mark.parametrize("glitch_samples", [[0], [-1], [0, -1]])
def test_analyze_waveform_ignores_single_sample_glitch_at_window_edge(glitch_samples):
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    iq = (0.5 * (np.tanh((time - 64) / 6) - np.tanh((time - 1088) / 6))).astype(complex)
    iq[glitch_samples] = 0.9
    waveform = Waveform(0, "Q00", 0.0, time, iq, DURATION_NS)

    result = analyze_waveform(waveform, snr_threshold=5.0, smoothing=5)

    assert result.edge_kind == "both"
    assert result.rise_ns == pytest.approx(64.0, abs=2)
    assert result.fall_ns == pytest.approx(1088.0, abs=2)


def test_select_delay_pairs_edges_of_pulse_broadened_beyond_cluster_tolerance():
    """Rise- and fall-implied midpoints differ by 80 ns, beyond CLUSTER_TOLERANCE_NS.

    At 1104 ns no capture holds both edges clear of the window ends, yet the
    pulse still fits the 1144 ns window with the relaxed 16 ns margin.
    """
    arrival_ns, width_ns = 1108.0, DURATION_NS + 80

    def capture(total_ns: float) -> Waveform:
        rng = np.random.default_rng(round(total_ns * 10))
        time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
        start = arrival_ns - total_ns
        envelope = 0.5 * (np.tanh((time - start) / 6) - np.tanh((time - start - width_ns) / 6))
        noise = rng.normal(size=QUEL1_SAMPLES) + 1j * rng.normal(size=QUEL1_SAMPLES)
        return Waveform(0, "Q00", total_ns, time, envelope * 0.3 + 0.002 * noise, DURATION_NS)

    coarse = analyze_waveforms([capture(total_delay_ns(d, 0)) for d in range(19)])
    assert not any(result.edge_kind == "both" for result in coarse)

    selection = select_delay(coarse, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "selected"
    assert selection.estimated_midpoint_ns == pytest.approx(arrival_ns + width_ns / 2, abs=4)
    assert selection.selected_total_ns is not None
    midpoint = arrival_ns + width_ns / 2 - selection.selected_total_ns
    assert midpoint == pytest.approx(QUEL1_CENTER_NS, abs=16)


def _edge_only(total_ns: float, *, rise_ns: float | None, fall_ns: float | None) -> EdgeResult:
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    waveform = Waveform(0, "Q00", total_ns, time, np.zeros(QUEL1_SAMPLES, complex), DURATION_NS)
    return EdgeResult(waveform, success=True, rise_ns=rise_ns, fall_ns=fall_ns, reason="ok")


@pytest.mark.parametrize("departure_ns", [1000.0 + 400.0, 1000.0 + 1700.0])
def test_select_delay_rejects_arrival_and_departure_from_unrelated_pulses(departure_ns):
    # Arrival at 1000 ns pairs with a departure 400 ns or 1700 ns later, outside
    # [0.5, 1.5] x the 1024 ns readout, so the two clusters are different pulses.
    results = [_edge_only(total, rise_ns=1000.0 - total, fall_ns=None) for total in (128.0, 256.0)]
    results += [
        _edge_only(total, rise_ns=None, fall_ns=departure_ns - total)
        for total in (departure_ns - 600.0, departure_ns - 472.0)
    ]

    selection = select_delay(results, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "conflicting_candidates"
    assert selection.selected_total_ns is None


def test_select_delay_pairs_single_rise_and_fall_by_midpoint():
    # Each edge is seen at only one delay, so neither forms a cluster on its own.
    arrival_ns = 1100.0
    results = [
        _edge_only(1024.0, rise_ns=arrival_ns - 1024.0, fall_ns=None),
        _edge_only(1152.0, rise_ns=None, fall_ns=arrival_ns + DURATION_NS - 1152.0),
    ]

    selection = select_delay(results, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "selected"
    assert selection.support_points == 2
    assert selection.estimated_midpoint_ns == pytest.approx(arrival_ns + DURATION_NS / 2)


def test_select_delay_accepts_short_pulse_broadened_beyond_nominal_ratio():
    # 128 ns readout broadened to 208 ns (> 1.5x nominal); both captures hold
    # both edges, so the arrival and departure clusters are the same pulse.
    arrival_ns, width_ns, nominal_ns = 800.0, 208.0, 128.0
    results = [
        EdgeResult(
            Waveform(
                0,
                "Q00",
                total,
                np.arange(QUEL1_SAMPLES) * SAMPLING_NS,
                np.zeros(QUEL1_SAMPLES, complex),
                nominal_ns,
            ),
            success=True,
            rise_ns=arrival_ns - total,
            fall_ns=arrival_ns + width_ns - total,
            edge_kind="both",
            reason="ok",
        )
        for total in (0.0, 128.0)
    ]

    selection = select_delay(results, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "selected"
    assert selection.selected_total_ns == 320.0
    assert selection.estimated_midpoint_ns == pytest.approx(arrival_ns + width_ns / 2)


# A 1024 ns readout whose ring-down broadens it to ~1165 ns, wider than the
# 1144 ns QuEL-1 window: rises are clean at 1/0..9/0 and falls at 10/0..18/0.
RINGDOWN_ARRIVAL_NS = 1200.0
RINGDOWN_WIDTH_NS = 1165.0


def _ringdown_capture(total_ns: float) -> Waveform:
    rng = np.random.default_rng(round(total_ns * 10))
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    start = RINGDOWN_ARRIVAL_NS - total_ns
    envelope = 0.5 * (np.tanh((time - start) / 6) - np.tanh((time - start - RINGDOWN_WIDTH_NS) / 6))
    noise = rng.normal(size=QUEL1_SAMPLES) + 1j * rng.normal(size=QUEL1_SAMPLES)
    iq = envelope * (0.3 + 0.4j) + 0.005 * noise
    return Waveform(0, "Q00", total_ns, time, iq, DURATION_NS)


def test_pipeline_centers_rise_and_nominal_duration_when_ringdown_exceeds_window():
    coarse = analyze_waveforms([_ringdown_capture(total_delay_ns(d, 0)) for d in range(19)])
    assert any(result.edge_kind == "rising_only" for result in coarse)
    assert any(result.edge_kind == "falling_only" for result in coarse)

    coarse_selection = select_delay(coarse, mux=0, center=QUEL1_CENTER_NS)

    assert coarse_selection.reason == "selected"
    assert coarse_selection.nominal_duration_fallback
    assert coarse_selection.selected_total_ns is not None
    delay, _ = split_total_delay(coarse_selection.selected_total_ns)

    # No word at the chosen block holds both edges, and too few hold a clean
    # rise or fall on their own, so the word sweep is pooled with the coarse sweep.
    fine = analyze_waveforms([_ringdown_capture(total_delay_ns(delay, w)) for w in (0, 4, 8, 12)])
    assert not any(result.edge_kind == "both" for result in fine)
    assert select_delay(fine, mux=0, center=QUEL1_CENTER_NS).reason == "insufficient_support"
    fine_selection = select_delay([*coarse, *fine], mux=0, center=QUEL1_CENTER_NS)
    assert fine_selection.reason == "selected"
    assert fine_selection.nominal_duration_fallback
    assert fine_selection.selected_total_ns is not None

    verification = analyze_waveforms([_ringdown_capture(fine_selection.selected_total_ns)])
    assert verification[0].fall_ns is None
    final = finalize_delay(verification, fine_selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.nominal_duration_fallback
    assert final.final_total_ns is not None
    rise = RINGDOWN_ARRIVAL_NS - final.final_total_ns
    assert final.predicted_pre_margin_ns is not None
    assert final.predicted_pre_margin_ns == pytest.approx(rise, abs=2)
    assert final.predicted_pre_margin_ns >= 32
    assert final.predicted_post_margin_ns is not None
    assert final.predicted_post_margin_ns >= 32
    assert rise + DURATION_NS <= QUEL1_SAMPLES * SAMPLING_NS - 32


def _rise_and_fall_clusters(
    arrival_ns: float, width_ns: float, nominal_ns: float
) -> list[EdgeResult]:
    """Return rises at two delays and falls at two others, never in one capture."""
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS

    def edge(total: float, rise: float | None, fall: float | None) -> EdgeResult:
        waveform = Waveform(0, "Q00", total, time, np.zeros(QUEL1_SAMPLES, complex), nominal_ns)
        return EdgeResult(waveform, success=True, rise_ns=rise, fall_ns=fall, reason="ok")

    departure = arrival_ns + width_ns
    return [edge(total, arrival_ns - total, None) for total in (512.0, 640.0)] + [
        edge(total, None, departure - total) for total in (departure - 600.0, departure - 472.0)
    ]


def test_select_delay_reports_pulse_does_not_fit_when_nominal_duration_exceeds_window():
    # Even the 1120 ns nominal pulse needs more than the 1144 ns window minus margins.
    results = _rise_and_fall_clusters(1000.0, 1250.0, 1120.0)

    selection = select_delay(results, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "pulse_does_not_fit"
    assert selection.selected_total_ns is None
    assert not selection.nominal_duration_fallback


def test_select_delay_keeps_observed_width_when_it_fits():
    results = _rise_and_fall_clusters(1000.0, 1060.0, DURATION_NS)

    selection = select_delay(results, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "selected"
    assert not selection.nominal_duration_fallback
    assert selection.estimated_midpoint_ns == pytest.approx(1000.0 + 1060.0 / 2)


def test_select_delay_does_not_fall_back_without_observed_rise():
    # Only falls are clustered; the rise would be inferred from fall - duration,
    # which ring-down shifts late, so no nominal-duration fallback is allowed.
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    departure, nominal = 2200.0, 1120.0
    results = [
        EdgeResult(
            Waveform(0, "Q00", total, time, np.zeros(QUEL1_SAMPLES, complex), nominal),
            success=True,
            fall_ns=departure - total,
            reason="ok",
        )
        for total in (departure - 600.0, departure - 472.0)
    ]

    selection = select_delay(results, mux=0, center=QUEL1_CENTER_NS)

    assert selection.reason == "pulse_does_not_fit"
    assert not selection.nominal_duration_fallback


def _rise_only_verification(
    rise_ns: float, *, nominal_ns: float, fallback: bool, selected: float = 1152.0
) -> tuple[list[EdgeResult], SelectionReport]:
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    waveform = Waveform(0, "Q00", selected, time, np.zeros(QUEL1_SAMPLES, complex), nominal_ns)
    result = EdgeResult(
        waveform, success=True, rise_ns=rise_ns, edge_kind="rising_only", reason="ok"
    )
    selection = SelectionReport(
        mux=0,
        reason="selected",
        center_ns=QUEL1_CENTER_NS,
        selected_total_ns=selected,
        supporting_targets=("Q00",),
        nominal_duration_fallback=fallback,
    )
    return [result], selection


def test_finalize_delay_verifies_rise_and_nominal_duration_after_fallback():
    results, selection = _rise_only_verification(48.0, nominal_ns=DURATION_NS, fallback=True)

    final = finalize_delay(results, selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.nominal_duration_fallback
    assert final.final_total_ns == 1152.0
    assert final.predicted_pre_margin_ns == pytest.approx(48.0)
    assert final.predicted_post_margin_ns == pytest.approx(1144.0 - 48.0 - DURATION_NS)


@pytest.mark.parametrize(
    ("rise_ns", "nominal_ns", "fallback", "reason"),
    [
        # Without the selection's fallback a missing fall still fails.
        (48.0, DURATION_NS, False, "missing_falling_edge"),
        (48.0, float("nan"), True, "missing_falling_edge"),
        # The nominal pulse would end past the window end.
        (48.0, 1120.0, True, "invalid_pulse_bounds"),
        # The nominal pulse lies in the window but cannot keep the relaxed margins.
        (10.0, 1120.0, True, "pulse_does_not_fit"),
    ],
)
def test_finalize_delay_keeps_guardrails_for_missing_fall(rise_ns, nominal_ns, fallback, reason):
    results, selection = _rise_only_verification(rise_ns, nominal_ns=nominal_ns, fallback=fallback)

    final = finalize_delay(results, selection, center=QUEL1_CENTER_NS)

    assert final.reason == reason
    assert final.final_total_ns is None


def test_finalize_delay_retries_nominal_duration_for_every_target_of_mixed_verification():
    # Q00 lost its fall past the window; Q01 still shows a ring-down fall at
    # 1130 ns, too late to keep margins. Both nominal pulses [16, 1040] fit.
    time = np.arange(QUEL1_SAMPLES) * SAMPLING_NS
    selected = 1152.0
    results = [
        EdgeResult(
            Waveform(0, target, selected, time, np.zeros(QUEL1_SAMPLES, complex), DURATION_NS),
            success=True,
            rise_ns=16.0,
            fall_ns=fall,
            reason="ok",
        )
        for target, fall in (("Q00", None), ("Q01", 1130.0))
    ]
    selection = SelectionReport(
        mux=0,
        reason="selected",
        center_ns=QUEL1_CENTER_NS,
        selected_total_ns=selected,
        supporting_targets=("Q00", "Q01"),
        nominal_duration_fallback=True,
    )

    final = finalize_delay(results, selection, center=QUEL1_CENTER_NS)

    assert final.reason == "ready"
    assert final.nominal_duration_fallback
    # The nominal pulses are recentered: 64 ns earlier leaves 80 ns and 40 ns.
    assert final.final_total_ns == total_delay_ns(8, 8)
    assert final.predicted_pre_margin_ns == pytest.approx(80.0)
    assert final.predicted_post_margin_ns == pytest.approx(40.0)
