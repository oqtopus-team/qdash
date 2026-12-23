"""The grid-search fits score their candidates in bounded batches, with unchanged results."""

from __future__ import annotations

import tracemalloc

import numpy as np
import pytest

from qdash_qblox.analysis import fitting

RNG = np.random.default_rng(11)


def ramsey(points: int) -> tuple[np.ndarray, np.ndarray]:
    t = np.linspace(16, 20_016, points)
    y = 0.5 * np.exp(-t / 9_000) * np.cos(2 * np.pi * 5e-4 * t + 0.3)
    return t, y + 0.01 * RNG.standard_normal(points)


def lorentzian(points: int) -> tuple[np.ndarray, np.ndarray]:
    f = np.linspace(-5e6, 5e6, points)
    y = 1e-3 - 0.7e-3 / (1 + ((f - 3e5) / 2.5e5) ** 2)
    return f, y + 5e-6 * RNG.standard_normal(points)


def rabi(points: int) -> tuple[np.ndarray, np.ndarray]:
    x = np.linspace(0, 0.3, points)
    y = 0.5 * (1 - np.cos(np.pi * x / 0.152))
    return x, y + 0.01 * RNG.standard_normal(points)


FITS = [
    pytest.param(fitting.fit_damped_cosine, ramsey, id="ramsey"),
    pytest.param(fitting.fit_lorentzian, lorentzian, id="lorentzian"),
    pytest.param(fitting.fit_cosine_rabi, rabi, id="rabi"),
]


def test_row_batches_cover_every_row_once_within_the_budget():
    batches = fitting._row_batches(10, 300, budget=1_000)
    assert [(s.start, s.stop) for s in batches] == [(0, 3), (3, 6), (6, 9), (9, 10)]
    assert fitting._row_batches(4, 5_000, budget=1_000) == [slice(i, i + 1) for i in range(4)]
    assert fitting._row_batches(0, 10) == []


@pytest.mark.parametrize(("fit", "data"), FITS)
def test_batched_scoring_finds_the_same_fit_as_one_batch(monkeypatch, fit, data):
    x, y = data(120)
    batched = fit(x, y)
    monkeypatch.setattr(fitting, "_MAX_GRID_ELEMENTS", 10**12)
    whole = fit(x, y)
    assert batched.params == whole.params
    assert batched.r2 == whole.r2
    assert batched.at_bound == whole.at_bound


@pytest.mark.parametrize(("fit", "data"), FITS)
def test_no_basis_exceeds_the_grid_budget(monkeypatch, fit, data):
    budget = 50_000
    monkeypatch.setattr(fitting, "_MAX_GRID_ELEMENTS", budget)
    sizes: list[int] = []
    for name in ("_project", "_solve_linear"):
        original = getattr(fitting, name)

        def spy(basis, y, original=original):
            sizes.append(basis.size)
            return original(basis, y)

        monkeypatch.setattr(fitting, name, spy)
    x, y = data(200)
    fit(x, y)
    assert sizes
    assert max(sizes) <= budget


@pytest.mark.parametrize(("fit", "data"), FITS)
def test_a_thousand_sample_sweep_fits_in_bounded_memory(fit, data):
    x, y = data(1_000)
    tracemalloc.start()
    try:
        result = fit(x, y)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    # Scoring the whole grid at once needed gigabytes (Ramsey: 8000 x 48 x 1000 values per
    # temporary); in batches the peak stays at a few temporaries of the budget.
    assert peak < 128 * 2**20
    assert result.r2 > 0.9
