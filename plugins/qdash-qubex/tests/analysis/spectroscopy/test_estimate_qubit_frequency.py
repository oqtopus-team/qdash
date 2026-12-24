import importlib
from collections.abc import Sequence
from types import SimpleNamespace

import numpy as np
import numpy.typing as npt
import plotly.graph_objects as go
import pytest

from qdash_qubex.analysis.spectroscopy.estimate_qubit_frequency import (
    MARKED_FIGURE_COLORBAR_TITLE,
    EstimateQubitFrequencyConfig,
    QubitResponse,
    estimate_and_mark_figure,
    estimate_qubit_frequency,
    recenter_phase_rows,
)

qubit_frequency = importlib.import_module(
    "qdash_qubex.analysis.spectroscopy.estimate_qubit_frequency"
)


def test_retry_with_trim_retries_one_additional_top_row(monkeypatch) -> None:
    calls: list[tuple[list[float], float]] = []

    class FakeQubitResponse:
        def __init__(
            self,
            _xs: Sequence[float],
            ys: Sequence[float],
            _zs: Sequence[Sequence[float]],
            config: EstimateQubitFrequencyConfig,
        ) -> None:
            calls.append((list(ys), config.top_power))
            self.f01 = SimpleNamespace(frequency=4.0) if len(ys) == 2 else None
            self.f12 = None

    monkeypatch.setattr(qubit_frequency, "QubitResponse", FakeQubitResponse)

    config = EstimateQubitFrequencyConfig(top_power=0.0)
    result = estimate_qubit_frequency(
        xs=[4.0, 4.1],
        ys=[-40.0, -30.0, -20.0, -10.0],
        zs=[
            [0.0, 0.0],
            [0.0, 0.0],
            [0.0, 0.0],
            [0.0, 0.0],
        ],
        config=config,
        retry_with_trim=True,
    )

    assert result.f01 is not None
    assert calls == [
        ([-40.0, -30.0, -20.0, -10.0], 0.0),
        ([-40.0, -30.0, -20.0], -10.0),
        ([-40.0, -30.0], -20.0),
    ]


def test_top_power_at_the_highest_row_is_rejected_before_any_retry_trim() -> None:
    # The reanalysis service drops rows at or above a top_power inside the sweep
    # before calling the estimator, because the estimator itself rejects it, even
    # with retry_with_trim, before the first retry can run.
    with pytest.raises(ValueError, match="top_power"):
        estimate_qubit_frequency(
            xs=[4.0, 4.1],
            ys=[-15.0, -10.0, -5.0],
            zs=[[0.0, 1.0], [0.0, 1.0], [0.0, 1.0]],
            config=EstimateQubitFrequencyConfig(top_power=-5.0, f01_height_min=8.0),
            retry_with_trim=True,
        )


POWERS = np.arange(-60.0, -4.0, 5.0)
F01_GHZ = 7.85
F02_HALF_GHZ = 7.75


def _qubex_median_wrap(rows: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    # Mirrors qubex scan_qubit_frequencies(): subtract each row's median phase and rewrap.
    wrapped = rows.copy()
    for i, row in enumerate(wrapped):
        wrapped[i] = ((row - (np.median(row) - np.pi)) % (2 * np.pi)) - np.pi
    return wrapped


def _power_broadened_scan(
    width_ghz: float, seed: int = 0, onset_db: float = -np.inf
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Return a qubex-style phase scan whose f01/f02-half peaks saturate and broaden."""
    xs = np.round(np.arange(F01_GHZ - width_ghz / 2, F01_GHZ + width_ghz / 2 + 1e-9, 0.005), 6)
    rng = np.random.default_rng(seed)
    rows = []
    for power in POWERS:
        drive = 10 ** ((power + 60) / 20)
        sigma = 0.006 + 0.002 * np.sqrt(drive)
        row = 2.9 * np.tanh(drive / 4 * np.exp(-((xs - F01_GHZ) ** 2) / (2 * sigma**2)))
        if power < onset_db:
            row[:] = 0.0
        if power >= -35:
            row += 2.9 * np.tanh(drive / 40 * np.exp(-((xs - F02_HALF_GHZ) ** 2) / (2 * sigma**2)))
        row = np.minimum(row, 2.9) + rng.normal(0.0, 0.04, xs.size)
        rows.append(np.angle(np.exp(1j * (row + rng.uniform(-np.pi, np.pi)))))
    return xs, _qubex_median_wrap(np.asarray(rows))


def test_recenter_phase_rows_removes_per_row_offsets_across_the_wrap() -> None:
    rng = np.random.default_rng(1)
    base = rng.normal(0.0, 0.05, (8, 20))
    base[:, 8:10] += 1.5
    # As in qubex output, only the high-power rows carry a background offset.
    offsets = np.array([0.0, 0.1, -0.1, 0.0, 0.05, 0.0, 3.0, -3.0])
    shifted = np.angle(np.exp(1j * (base + offsets[:, np.newaxis])))

    aligned = recenter_phase_rows(shifted)

    np.testing.assert_allclose(aligned, base - base[:, :8].mean(axis=1, keepdims=True), atol=0.05)


def test_recenter_phase_rows_returns_non_phase_data_unchanged() -> None:
    zs = np.array([[0.0, 5.0, 0.0, 0.0], [10.0, 0.0, 0.0, 0.0]])

    aligned = recenter_phase_rows(zs)

    assert aligned is not zs
    np.testing.assert_array_equal(aligned, zs)


@pytest.mark.parametrize("width_ghz", [0.6, 1.2, 3.0])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_narrow_window_row_median_inversion_still_detects_f01(width_ghz: float, seed: int) -> None:
    xs, zs = _power_broadened_scan(width_ghz, seed)
    if width_ghz == 0.6:
        # qubex's row median lands on the broadened peaks, so the background of the
        # top rows is flipped to about +/-pi and f01 loses its link to the top row.
        assert np.all(np.abs(np.median(zs[-2:, :10], axis=1)) > 2.0)

    result = estimate_qubit_frequency(xs.tolist(), POWERS.tolist(), zs.tolist())

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(F01_GHZ, abs=0.01)
    assert result.f01.repr_db <= -50.0


def test_wide_positive_peak_does_not_inflate_the_binarization_scale() -> None:
    xs = np.round(np.linspace(7.5, 8.1, 40), 6)
    rng = np.random.default_rng(3)
    zs = rng.normal(0.0, 0.05, (POWERS.size, xs.size))
    center = 20
    for i, power in enumerate(POWERS):
        if power >= -50:
            half = 1 + (i - 2)
            zs[i, center - half : center + half] = 3.0
    peak_fraction = float(np.mean(zs > 2.0))
    assert 0.2 <= peak_fraction <= 0.3
    # A plain global z-score would need +3 sigma > pi, which phase can never reach.
    assert zs.mean() + 3 * zs.std() > np.pi

    result = estimate_qubit_frequency(xs.tolist(), POWERS.tolist(), zs.tolist())

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[center], abs=0.02)
    assert result.f01.repr_db == pytest.approx(-50.0)


def test_weak_signal_keeps_plain_zscore_sensitivity() -> None:
    xs = np.round(np.linspace(7.5, 8.1, 60), 6)
    rng = np.random.default_rng(4)
    zs = rng.normal(0.0, 0.01, (POWERS.size, xs.size))
    zs[:, 30:32] += 0.2
    assert zs.std() < 0.25

    result = estimate_qubit_frequency(xs.tolist(), POWERS.tolist(), zs.tolist())

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[30], abs=0.011)
    assert result.f01.repr_db == pytest.approx(-60.0)


def test_standardize_keeps_degenerate_std_error() -> None:
    with pytest.raises(ValueError, match="degenerate std"):
        QubitResponse.standardize(np.zeros((3, 4)))


def _phase_figure(xs: npt.NDArray[np.float64], zs: npt.NDArray[np.float64]) -> go.Figure:
    return go.Figure(go.Heatmap(x=xs, y=POWERS, z=zs, colorbar={"title": {"text": "Phase (rad)"}}))


def test_marked_figure_shows_abs_phase_shift_without_touching_raw_figure() -> None:
    xs, zs = _power_broadened_scan(0.6)
    raw_fig = _phase_figure(xs, zs)

    marked_fig, result = estimate_and_mark_figure(raw_fig)

    assert result.f01 is not None
    np.testing.assert_array_equal(np.asarray(raw_fig.data[0].z), zs)
    assert raw_fig.data[0].colorbar.title.text == "Phase (rad)"
    marked_z = np.asarray(marked_fig.data[0].z)
    assert marked_z.shape == zs.shape
    assert marked_z.min() >= 0.0
    assert marked_z.max() <= np.pi + 1e-9
    np.testing.assert_allclose(marked_z, np.abs(recenter_phase_rows(zs)))
    assert marked_fig.data[0].colorbar.title.text == MARKED_FIGURE_COLORBAR_TITLE
    assert len(marked_fig.data) == 2
    assert len(raw_fig.data) == 1


def test_marked_figure_keeps_non_phase_heatmap_values() -> None:
    xs = np.round(np.linspace(7.5, 8.1, 20), 6)
    zs = np.zeros((POWERS.size, xs.size))
    zs[:, 10] = 10.0
    raw_fig = _phase_figure(xs, zs)

    marked_fig, _ = estimate_and_mark_figure(raw_fig)

    np.testing.assert_array_equal(np.asarray(marked_fig.data[0].z), zs)
    assert marked_fig.data[0].colorbar.title.text == "Phase (rad)"


ALPHA_GHZ = -0.3
MULTIPHOTON_F02_HALF_GHZ = F01_GHZ + ALPHA_GHZ / 2
F03_THIRD_GHZ = F01_GHZ + ALPHA_GHZ
F04_QUARTER_GHZ = F01_GHZ + 1.5 * ALPHA_GHZ


def _dip(xs: npt.NDArray[np.float64], center: float, depth: float) -> npt.NDArray[np.float64]:
    return depth * np.exp(-((xs - center) ** 2) / (2 * 0.006**2))


def _multiphoton_scan(
    sign: float, seed: int
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Return a qubex-style scan whose f01/f02-half lines fade as f03/3 and f04/4 appear.

    The three highest-power rows also carry a large, noisy background distortion.
    """
    xs = np.round(np.arange(7.3, 8.0 + 1e-9, 0.005), 6)
    rng = np.random.default_rng(seed)
    rows = []
    for power in POWERS:
        row = rng.normal(0.0, 0.04, xs.size)
        if power <= -25:
            row += sign * _dip(xs, F01_GHZ, 1.0)
        if -45 <= power <= -25:
            row += sign * _dip(xs, MULTIPHOTON_F02_HALF_GHZ, 0.8)
        if power >= -20:
            row += sign * _dip(xs, F03_THIRD_GHZ, 1.2)
            row += sign * _dip(xs, F04_QUARTER_GHZ, 1.2)
        if power >= -15:
            row += 1.2 * np.sin(2 * np.pi * (xs - 7.3) / 0.23) + rng.normal(0.0, 0.5, xs.size)
        rows.append(np.angle(np.exp(1j * (row + rng.uniform(-np.pi, np.pi)))))
    return xs, _qubex_median_wrap(np.asarray(rows))


@pytest.mark.parametrize("sign", [1.0, -1.0])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_faded_f01_and_two_photon_line_win_over_high_power_multiphoton_lines(
    sign: float, seed: int
) -> None:
    xs, zs = _multiphoton_scan(sign, seed)

    result = estimate_qubit_frequency(xs.tolist(), POWERS.tolist(), zs.tolist())

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(F01_GHZ, abs=0.006)
    assert result.f01.repr_db == pytest.approx(-60.0)
    assert result.f12 is not None
    assert result.f12.frequency == pytest.approx(MULTIPHOTON_F02_HALF_GHZ, abs=0.006)
    assert result.anharmonicity == pytest.approx(2 * (result.f12.frequency - result.f01.frequency))
    assert result.anharmonicity == pytest.approx(ALPHA_GHZ, abs=0.015)


def _quiet_phase(seed: int, n_cols: int = 120) -> tuple[list[float], npt.NDArray[np.float64]]:
    xs = np.round(np.linspace(7.5, 8.1, n_cols), 6).tolist()
    zs = np.random.default_rng(seed).normal(0.0, 0.02, (POWERS.size, n_cols))
    return xs, zs


def _add_noise_specks(zs: npt.NDArray[np.float64]) -> None:
    zs[0, 10:16] = 1.5
    zs[1:3, 30:34] = -1.5
    zs[0:5, 90] = 1.5
    # Span 15 dB, enough for the height minimum, but too few pixels for a line.
    zs[4:7, 50:52] = 1.5
    zs[6:9, 100:104] = -1.5


def test_low_power_noise_specks_do_not_hijack_f01() -> None:
    xs, zs = _quiet_phase(seed=5)
    _add_noise_specks(zs)
    zs[3:, 60:62] = 1.0

    result = estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist())

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[60], abs=0.006)
    assert result.f01.repr_db == pytest.approx(-45.0)


def test_low_power_noise_specks_alone_do_not_produce_f01() -> None:
    xs, zs = _quiet_phase(seed=6)
    _add_noise_specks(zs)

    result = estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist())

    assert result.f01 is None
    assert result.f12 is None


def test_narrow_top_touching_speck_does_not_produce_f01() -> None:
    xs, zs = _quiet_phase(seed=8)
    # Widths 1, 2, 3 over the top three rows: a 15 dB span with only 6 pixels.
    zs[-3, 60] = 1.5
    zs[-2, 60:62] = 1.5
    zs[-1, 60:63] = 1.5

    response = QubitResponse(xs, POWERS.tolist(), zs.tolist(), EstimateQubitFrequencyConfig())

    assert response.label_spans_db[int(response.zs_labeled[-1, 60])] == pytest.approx(15.0)
    assert response.f01 is None


def test_detached_region_must_span_f01_height_min_on_its_own() -> None:
    xs, zs = _quiet_phase(seed=7)
    f01_col, short_col = 80, 40
    # Detached line covering -60..-45 dB: a 20 dB span that clears f12_height_min only.
    zs[0:4, short_col : short_col + 5] = 1.0
    zs[4:, f01_col : f01_col + 2] = 1.0
    config = EstimateQubitFrequencyConfig(
        f01_height_min=30.0, f12_height_min=10.0, f12_distance_max=0.5
    )

    result = estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist(), config)

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[f01_col], abs=0.006)
    assert result.f01.repr_db == pytest.approx(-40.0)
    assert result.f12 is not None
    assert result.f12.frequency == pytest.approx(xs[short_col], abs=0.006)

    zs[4:, f01_col : f01_col + 2] = 0.0
    assert estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist(), config).f01 is None


def test_noiseless_phase_rows_standardize_without_division_by_zero() -> None:
    xs = np.round(np.linspace(7.5, 8.1, 40), 6).tolist()
    zs = np.zeros((POWERS.size, 40))
    zs[2:, 20:22] = 1.0

    with np.errstate(all="raise"):
        standardized = QubitResponse.standardize(zs)
        result = estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist())

    assert np.all(np.isfinite(standardized))
    np.testing.assert_array_equal(standardized[:2], 0.0)
    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[20], abs=0.016)
    assert result.f01.repr_db == pytest.approx(-50.0)
    # Two 1.0 rad columns over levers 50..5 dB in 5 dB steps.
    assert result.f01.moment == pytest.approx(2 * 275.0 * 5.0)
    assert result.f01.quality_level == 2


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_narrow_window_with_delayed_onset_still_detects_f01(seed: int) -> None:
    xs, zs = _power_broadened_scan(0.6, seed, onset_db=-45.0)

    result = estimate_qubit_frequency(xs.tolist(), POWERS.tolist(), zs.tolist())

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(F01_GHZ, abs=0.01)
    assert result.f01.repr_db == pytest.approx(-45.0)


def _stacked_regions_phase() -> tuple[list[float], npt.NDArray[np.float64]]:
    """Return a noiseless scan with a 20 dB region stacked above a 35 dB one at columns 80-81."""
    xs = np.round(np.linspace(7.5, 8.1, 120), 6).tolist()
    zs = np.zeros((POWERS.size, 120))
    zs[0:4, 78:83] = 1.0
    zs[5:, 80:82] = 1.0
    return xs, zs


def test_short_region_above_a_valid_f01_region_does_not_mask_it() -> None:
    xs, zs = _stacked_regions_phase()
    config = EstimateQubitFrequencyConfig(f01_height_min=30.0, f12_height_min=10.0)

    result = estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist(), config)

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[80])
    assert result.f01.idx_y == 5
    assert result.f01.repr_db == pytest.approx(-35.0)
    # Two 1.0 rad columns over levers 35..5 dB in 5 dB steps.
    assert result.f01.moment == pytest.approx(2 * 140.0 * 5.0)
    assert result.f01.quality_level == 1


def test_short_region_above_a_valid_f12_region_does_not_mask_it() -> None:
    xs, zs = _stacked_regions_phase()
    # Full-height and stronger, so it wins the f01 tie-break against the short region.
    zs[:, 110:112] = 1.5
    config = EstimateQubitFrequencyConfig(f01_height_min=10.0, f12_height_min=30.0)

    result = estimate_qubit_frequency(xs, POWERS.tolist(), zs.tolist(), config)

    assert result.f01 is not None
    assert result.f01.frequency == pytest.approx(xs[110])
    assert result.f12 is not None
    assert result.f12.frequency == pytest.approx(xs[80])
    assert result.f12.idx_y == 5
