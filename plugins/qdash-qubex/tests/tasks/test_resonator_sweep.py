"""Median-centered resonator spectroscopy sweep of CheckResonatorSpectroscopy."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import pytest

from qdash_qubex.tasks.cw._resonator_sweep import (
    centered_abs_phase_shift,
    supports_centered_sweep,
)
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import CheckResonatorSpectroscopy

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

FREQUENCIES = np.arange(10.0, 10.2, 0.001)
RESONANCES = (10.05, 10.15)


def _dips(frequencies: np.ndarray, depth: float = 1.5) -> np.ndarray:
    """Signed phase-difference response of two resonators: negative Lorentzian dips."""
    return -sum(depth / (1.0 + ((frequencies - f0) / 0.002) ** 2) for f0 in RESONANCES)


def _peaks(row: np.ndarray) -> list[int]:
    """Local maxima above half the row maximum."""
    threshold = 0.5 * float(np.max(row))
    return [
        index
        for index in range(1, row.size - 1)
        if row[index] > threshold and row[index] > row[index - 1] and row[index] >= row[index + 1]
    ]


def test_zero_median_row_is_unchanged() -> None:
    signed = np.zeros(FREQUENCIES.size - 1)
    signed[50:53] = [-0.4, -1.5, -0.4]
    signed[150] = 0.6

    np.testing.assert_array_equal(centered_abs_phase_shift(signed), np.abs(signed))


@pytest.mark.parametrize("offset", [0.85, 0.27])
def test_residual_delay_offset_no_longer_folds_dips_into_double_peaks(offset: float) -> None:
    frequencies = FREQUENCIES[:-1]
    signed = _dips(frequencies) + offset

    folded = np.abs(signed)
    centered = centered_abs_phase_shift(signed)

    resonance_indices = [int(np.argmin(np.abs(frequencies - f0))) for f0 in RESONANCES]
    # Uncentered, each dip crossing zero folds into a notch below the |offset| baseline.
    for index in resonance_indices:
        assert folded[index - 5 : index + 6].min() < abs(offset)
    assert _peaks(centered) == resonance_indices
    # Only the Lorentzian tails move the median off the offset, by a few mrad.
    np.testing.assert_allclose(centered, np.abs(_dips(frequencies)), atol=0.02)


def test_non_finite_points_are_ignored_for_the_median_and_kept() -> None:
    signed = np.array([0.3, 0.3, np.nan, -1.0, 0.3])

    np.testing.assert_allclose(
        centered_abs_phase_shift(signed), [0.0, 0.0, np.nan, 1.3, 0.0], equal_nan=True
    )


class QubexLikeExperiment:
    """Experiment exposing the Qubex sweep primitives, with a residual delay offset."""

    def __init__(self, offset: float) -> None:
        self.offset = offset
        self.delay_calls: list[tuple[str, dict[str, Any]]] = []
        self.scan_calls: list[tuple[str, dict[str, Any]]] = []
        self.resonator_spectroscopy = MagicMock(side_effect=AssertionError("not centered"))
        self.ctx = SimpleNamespace(
            experiment_system=SimpleNamespace(
                get_mux_by_qubit=lambda _label: SimpleNamespace(label="MUX08")
            )
        )
        self.calib_note = MagicMock()

    def measure_electrical_delay(self, target: str, **kwargs: Any) -> float:
        self.delay_calls.append((target, kwargs))
        return 42.0

    def scan_resonator_frequencies(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.scan_calls.append((target, kwargs))
        frequencies = np.asarray(kwargs["frequency_range"], dtype=float)
        return {"phases_diff": _dips(frequencies[:-1]) + self.offset}


def _task(monkeypatch: pytest.MonkeyPatch, exp: Any) -> CheckResonatorSpectroscopy:
    task = CheckResonatorSpectroscopy()
    task.run_parameters["frequency_range"].value = (10.0, 10.2, 0.001)
    task.run_parameters["power_range"].value = (-20, 0, 10)
    task.run_parameters["shots"].value = 321
    task.run_parameters["interval"].value = 654.0
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, qid: "R" + f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    return task


@pytest.mark.parametrize("batch", [False, True])
def test_run_centers_each_power_row_before_taking_the_absolute_value(
    monkeypatch, batch: bool
) -> None:
    exp = QubexLikeExperiment(offset=0.85)
    task = _task(monkeypatch, exp)
    backend = cast("QubexBackend", MagicMock())

    result = (
        task.batch_runner.run(backend, ["32", "33"]) if batch else task.run(backend, "32")
    ).raw_result

    assert exp.delay_calls == [
        ("Q32", {"n_shots": 321, "shot_interval": 654.0, "plot": False, "confirm": False})
    ]
    assert [kwargs["readout_amplitude"] for _, kwargs in exp.scan_calls] == pytest.approx(
        [0.1, 10 ** (-10 / 20)]
    )
    for target, kwargs in exp.scan_calls:
        assert target == "Q32"
        assert kwargs["electrical_delay"] == 42.0
        assert (kwargs["n_shots"], kwargs["shot_interval"]) == (321, 654.0)
        assert (kwargs["plot"], kwargs["save_image"]) == (False, False)
    exp.resonator_spectroscopy.assert_not_called()
    data = result["data"]
    assert data.shape == (2, FREQUENCIES.size)
    resonance_indices = [int(np.argmin(np.abs(FREQUENCIES - f0))) for f0 in RESONANCES]
    for row in data:
        assert _peaks(row) == resonance_indices
        assert np.median(row) == pytest.approx(0.0, abs=0.05)
    np.testing.assert_allclose(result["power_range"], [-20.0, -10.0])
    heatmap = result["fig"].data[0]
    np.testing.assert_allclose(np.asarray(heatmap.z), data)
    assert result["fig"].layout.title.text == "Resonator spectroscopy : MUX08"


def test_experiment_without_sweep_primitives_falls_back_to_resonator_spectroscopy(
    monkeypatch,
) -> None:
    class PlainExperiment:
        def __init__(self) -> None:
            self.resonator_spectroscopy = MagicMock(return_value={"fig": None})

    exp = PlainExperiment()
    task = _task(monkeypatch, exp)

    task.run(cast("QubexBackend", MagicMock()), "0")

    assert not supports_centered_sweep(exp)
    assert not supports_centered_sweep(MagicMock())
    kwargs = exp.resonator_spectroscopy.call_args.kwargs
    assert kwargs["target"] == "Q00"
    assert (kwargs["n_shots"], kwargs["shot_interval"]) == (321, 654.0)
