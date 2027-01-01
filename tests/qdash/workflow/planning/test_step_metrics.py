"""Which call and output a step-level metric is read from."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.datamodel.calibration_spec import BRINGUP_METRICS, STEP_CATALOG, CalibrationSpec
from qdash.workflow.core import evaluate_gate
from qdash.workflow.planning.graph import CalibrationSegment, lower_calibration_spec
from qdash.workflow.planning.step_metrics import STEP_METRIC_SOURCES
from qdash.workflow.service.barriers.bringup import bringup_metrics

from ..core.fakes import CheckFreq

RESONATOR, CHEVRON = "CheckResonatorSpectroscopy", "CheckAdaptiveChevron"


def test_every_step_metric_of_the_catalog_has_a_source() -> None:
    cataloged = {t: e.step_metrics for t, e in STEP_CATALOG.items() if e.step_metrics}

    assert {t: tuple(sources) for t, sources in STEP_METRIC_SOURCES.items()} == cataloged
    assert cataloged == {"BringUp": BRINGUP_METRICS}


@pytest.mark.parametrize(
    ("metric", "calls", "value"),
    [
        ("qubit_frequency", [(CHEVRON, {"qubit_frequency": 6.0}), (CHEVRON, {})], None),
        ("qubit_frequency", [(CHEVRON, {}), (CHEVRON, {"qubit_frequency": 6.0})], 6.0),
        # Another task's output of the same name is not the step's metric.
        ("qubit_frequency", [(RESONATOR, {"qubit_frequency": 6.0})], None),
        ("readout_frequency", [(RESONATOR, {"estimated_resonator_frequency": 7.0})], 7.0),
        (
            "readout_frequency",
            [
                (
                    RESONATOR,
                    {"readout_frequency": {"value": None}, "estimated_resonator_frequency": 7.0},
                )
            ],
            7.0,
        ),
        (
            "readout_frequency",
            [(RESONATOR, {"readout_frequency": 6.0, "estimated_resonator_frequency": 7.0})],
            6.0,
        ),
        # A measured zero is a value, which no estimate replaces.
        (
            "readout_frequency",
            [(RESONATOR, {"readout_frequency": 0.0, "estimated_resonator_frequency": 7.0})],
            0.0,
        ),
    ],
)
def test_a_filter_and_the_step_result_read_the_same_value(
    metric: str, calls: list[tuple[str, dict[str, Any]]], value: float | None
) -> None:
    threshold = 5.0
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": ["0"]},
            "steps": [
                {
                    "type": "BringUp",
                    "step_id": "bringup",
                    "tasks": [{"name": n, "call_id": f"c{i}"} for i, (n, _) in enumerate(calls)],
                },
                {
                    "type": "FilterByMetric",
                    "step": "bringup",
                    "metric": metric,
                    "threshold": threshold,
                },
            ],
        }
    )
    registry = {n: type(n, (CheckFreq,), {"name": n}) for n in (RESONATOR, CHEVRON)}
    [segment] = lower_calibration_spec(
        spec, step_targets={"bringup": ["0"]}, task_registry=registry
    )
    assert isinstance(segment, CalibrationSegment)
    [gate] = segment.plan.gates
    outputs = {f"bringup:c{i}@0": output for i, (_, output) in enumerate(calls)}
    raw = {
        "calls": [
            {"call_id": f"c{i}", "name": n, "status": "success", "output": output}
            for i, (n, output) in enumerate(calls)
        ]
    }

    decision = evaluate_gate(gate, dict.fromkeys(outputs, "succeeded"), outputs)

    assert bringup_metrics(raw).get(metric) == value
    passes = value is not None and value >= threshold
    assert decision.state == ("eligible" if passes else "excluded")
    if value is None:
        assert decision.reason == f"missing metric {metric}"
