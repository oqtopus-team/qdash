"""Crosstalk models and the three engine laws: downward-closed, local, pure."""

from __future__ import annotations

import math

import numpy as np
import pytest

from qdash.workflow.core.crosstalk import ActiveSet, NoCrosstalk
from qdash.workflow.core.operation import Batch, TaskRun
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.scheduler import Scheduler

from ._sim_crosstalk import CrosstalkBudget, DistanceRule
from .helpers import line_adjacency, line_device, op, profile

LINE = line_adjacency(12)
NOW = ParamStore().view(0.0)


def distance_model() -> DistanceRule:
    return DistanceRule({"CR": 3, "Crosstalk": 2}, LINE)


def budget_model(margin: float = 0.0) -> CrosstalkBudget:
    matrix = {(str(a), str(b)): 0.3 for a in range(12) for b in range(12) if abs(a - b) == 1}
    return CrosstalkBudget(matrix, {"T": 0.5}, uncertainty_margin=margin)


def test_no_crosstalk_declares_its_provenance():
    model = NoCrosstalk()
    assert model.provenance == "none"
    assert model.admissible(op("a", ["0"]), ActiveSet([op("b", ["0"])]), NOW)


def test_distance_exclusion_keeps_cr_away_from_neighbors():
    model = distance_model()
    active = ActiveSet([op("cr", ["0-1"], task="CR")])
    assert not model.admissible(op("near", ["3"]), active, NOW)
    assert model.admissible(op("far", ["4"]), active, NOW)
    neighbors = ActiveSet([op("a", ["5"])])
    assert model.admissible(op("b", ["6"]), neighbors, NOW)


def test_intentional_couplings_exempt_crosstalk_characterization():
    model = distance_model()
    active = ActiveSet([op("drive", ["1"])])
    plain = op("xt", ["2"], task="Crosstalk")
    assert not model.admissible(plain, active, NOW)
    intended = op("xt", ["2"], task="Crosstalk", intentional_couplings=frozenset({("2", "1")}))
    assert model.admissible(intended, active, NOW)


def test_additive_budget_sums_aggressors_on_each_victim():
    model = budget_model()
    store = ParamStore()
    both = ActiveSet([op("a", ["0"]), op("b", ["2"])])
    assert not model.admissible(op("victim", ["1"]), both, store.view(1.0))
    one = ActiveSet([op("a", ["0"])])
    assert model.admissible(op("victim", ["1"]), one, store.view(1.0))
    assert not model.admissible(
        op("aggressor", ["2"]), ActiveSet([op("a", ["0"]), op("v", ["1"])]), store.view(1.0)
    )


def test_additive_budget_uses_measured_crosstalk_from_store():
    model = budget_model()
    store = ParamStore()
    active = ActiveSet([op("a", ["0"]), op("b", ["2"])])
    victim = op("victim", ["1"])
    assert not model.admissible(victim, active, store.view(1.0))
    store.commit(("0-1", "crosstalk"), 0.05, at=0.0, source_op_id="xt")
    assert model.admissible(victim, active, store.view(1.0))
    assert not budget_model(margin=0.2).admissible(victim, active, store.view(1.0))


def test_additive_budget_respects_intentional_couplings():
    model = budget_model()
    active = ActiveSet([op("a", ["0"]), op("b", ["2"])])
    intended = op("xt", ["1"], intentional_couplings=frozenset({("1", "0")}))
    assert model.admissible(intended, active, NOW)


def test_engine_reports_crosstalk_rejections():
    device = line_device(8, mux_size=1)
    engine = Scheduler(device, profile(), crosstalk=distance_model())
    cr, near = op("cr", ["0-1"], task="CR"), op("near", ["3"])
    engine.submit([cr, near])
    engine.admit(Batch("b1", (cr,)), 0.0)
    assert engine.can_admit(Batch("b2", (near,)), 0.0).reason.endswith("crosstalk")
    assert engine.can_admit(Batch("b3", (cr, near)), 0.0).reason.endswith("not_ready")


def _random_ops(rng: np.random.Generator, count: int) -> list[TaskRun]:
    ops = []
    for i in range(count):
        q = int(rng.integers(0, 11))
        if rng.random() < 0.3:
            ops.append(op(f"o{i}", [f"{q}-{q + 1}"], task="CR"))
        else:
            task = "Crosstalk" if rng.random() < 0.2 else "T"
            ops.append(op(f"o{i}", [str(q)], task=task))
    return ops


@pytest.mark.parametrize("model_factory", [distance_model, budget_model])
def test_models_are_downward_closed(model_factory):
    model = model_factory()
    rng = np.random.default_rng(1)
    store = ParamStore()
    for _trial in range(200):
        *active_ops, candidate = _random_ops(rng, int(rng.integers(2, 6)))
        if not model.admissible(candidate, ActiveSet(active_ops), store.view(1.0)):
            continue
        for drop in range(len(active_ops)):
            subset = active_ops[:drop] + active_ops[drop + 1 :]
            assert model.admissible(candidate, ActiveSet(subset), store.view(1.0))


@pytest.mark.parametrize("model_factory", [distance_model, budget_model])
def test_models_are_pure(model_factory):
    model = model_factory()
    rng = np.random.default_rng(2)
    store = ParamStore()
    store.commit(("3-4", "crosstalk"), 0.1, at=0.0, source_op_id="x")
    before = store.values()
    for _trial in range(100):
        *active_ops, candidate = _random_ops(rng, 4)
        first = model.admissible(candidate, ActiveSet(active_ops), store.view(1.0))
        again = model.admissible(candidate, ActiveSet(reversed(active_ops)), store.view(1.0))
        assert first == again
    assert store.values() == before


@pytest.mark.parametrize("model_factory", [distance_model, budget_model])
def test_models_are_local(model_factory):
    model = model_factory()
    store = ParamStore()
    candidate = op("c", ["1"])
    active = [op("a", ["0"]), op("b", ["2"])]
    verdict = model.admissible(candidate, ActiveSet(active), store.view(1.0))
    far = [*active, op("far", ["10"]), op("far-cr", ["8-9"], task="CR")]
    assert model.admissible(candidate, ActiveSet(far), store.view(1.0)) == verdict


def test_additive_budget_ignores_expired_and_future_measurements():
    model = CrosstalkBudget({("0", "1"): 1.0}, {"T": 0.5})
    active = ActiveSet([op("a", ["0"])])
    victim = op("victim", ["1"])
    store = ParamStore()
    store.commit(("0-1", "crosstalk"), 0.0, at=0.0, source_op_id="xt", ttl_s=10.0)
    assert model.admissible(victim, active, store.view(5.0))
    assert not model.admissible(victim, active, store.view(10.0))
    future = ParamStore()
    future.commit(("0-1", "crosstalk"), 0.0, at=5.0, source_op_id="xt")
    assert not model.admissible(victim, active, future.view(1.0))
    future.invalidate(("0-1", "crosstalk"), by="drift")
    assert not model.admissible(victim, active, future.view(6.0))


@pytest.mark.parametrize("measured", [math.nan, math.inf, True])
def test_the_store_refuses_measurements_a_budget_could_misread(measured):
    with pytest.raises(ValueError, match="crosstalk"):
        ParamStore().commit(("0-1", "crosstalk"), measured, at=0.0, source_op_id="xt")


@pytest.mark.parametrize("measured", [-0.6, "0.0"])
def test_additive_budget_falls_back_on_invalid_measurements(measured):
    model = CrosstalkBudget({("0", "1"): 1.0}, {"T": 0.5})
    store = ParamStore()
    store.commit(("0-1", "crosstalk"), measured, at=0.0, source_op_id="xt")
    assert not model.admissible(op("victim", ["1"]), ActiveSet([op("a", ["0"])]), store.view(1.0))


@pytest.mark.parametrize(
    ("strength", "tolerance", "margin"),
    [
        (-0.6, 0.5, 0.0),
        (math.nan, 0.5, 0.0),
        (math.inf, 0.5, 0.0),
        (0.1, 0.5, -0.1),
        (0.1, 0.5, math.nan),
        (0.1, math.nan, 0.0),
        (0.1, -1.0, 0.0),
    ],
)
def test_additive_budget_rejects_unsafe_parameters(strength, tolerance, margin):
    with pytest.raises(ValueError, match=r"finite|tolerances"):
        CrosstalkBudget({("0", "1"): strength}, {"T": tolerance}, uncertainty_margin=margin)


def test_distance_exclusion_rejects_nonpositive_distance():
    with pytest.raises(ValueError, match="at least 1"):
        DistanceRule({"CR": 0}, LINE)
