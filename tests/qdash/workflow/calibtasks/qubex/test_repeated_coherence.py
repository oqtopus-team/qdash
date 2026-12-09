"""Shared statistics and fluctuation figure of CheckT1Average and CheckT2EchoAverage."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.workflow.calibtasks.base import RunResult
from qdash.workflow.calibtasks.qubex.one_qubit_coarse._repeated_coherence import (
    make_fluctuation_figure,
    mean_and_std,
)
from qdash.workflow.calibtasks.qubex.one_qubit_coarse.check_t1_average import CheckT1Average
from qdash.workflow.calibtasks.qubex.one_qubit_coarse.check_t2_echo_average import (
    CheckT2EchoAverage,
)

if TYPE_CHECKING:
    from qdash.workflow.backends.qubex import QubexBackend
else:
    QubexBackend = Any


def test_mean_and_std_uses_sample_deviation() -> None:
    assert mean_and_std(np.array([10.0, 12.0, 14.0])) == pytest.approx((12.0, 2.0))
    assert mean_and_std(np.array([7.5])) == (7.5, 0.0)


def test_fluctuation_figure_names_quantity_and_summary() -> None:
    fig = make_fluctuation_figure(
        np.array([10.0, 12.0, 14.0]),
        np.array([0.1, 0.1, 0.1]),
        np.array([0.9, 0.95, 0.99]),
        "3",
        quantity="T2 Echo",
        r2_threshold=0.7,
    )

    titles = [annotation.text for annotation in fig.layout.annotations]
    assert titles[:4] == [
        "T2 Echo Time Series",
        "Relative Fluctuation (%)",
        "T2 Echo Histogram",
        "R² per Run",
    ]
    assert "Mean: 12.0 μs" in titles
    assert "Threshold: 0.7" in titles
    assert fig.layout.title.text == "T2 Echo Fluctuation - 3 (Mean: 12.0, Std: 2.0, CV: 16.7%)"
    assert [trace.name for trace in fig.data] == [
        "T2 Echo",
        "Fluctuation",
        "T2 Echo Distribution",
        "R²",
    ]
    assert list(fig.data[1].y) == pytest.approx([-100 / 6, 0.0, 100 / 6])


@pytest.mark.parametrize(
    ("task_type", "prefix", "output", "quantity"),
    [
        (CheckT1Average, "t1", "t1_average", "T1"),
        (CheckT2EchoAverage, "t2", "t2_echo_average", "T2 Echo"),
    ],
)
def test_average_postprocess_writes_statistics_and_figures(
    task_type: type[CheckT1Average] | type[CheckT2EchoAverage],
    prefix: str,
    output: str,
    quantity: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = task_type()
    fit_figure = go.Figure()
    run = SimpleNamespace(data={"Q00": SimpleNamespace(fit=lambda: {"fig": fit_figure})})
    raw_result = {
        f"{prefix}_values": [10.0, 14.0],
        f"{prefix}_err_values": [0.2, 0.3],
        "r2_values": [0.9, 0.95],
        "results": [run, run],
        "label": "Q00",
    }
    monkeypatch.setattr(task, "get_experiment", lambda _backend: None)

    result = task.postprocess(
        cast("QubexBackend", SimpleNamespace()), "exec-1", RunResult(raw_result=raw_result), "0"
    )

    std = float(np.std([10.0, 14.0], ddof=1))
    average = result.output_parameters[output]
    assert average.value == pytest.approx(12.0)
    assert average.error == pytest.approx(std)
    assert result.output_parameters[output.replace("_average", "_std")].value == pytest.approx(std)
    assert average.execution_id == "exec-1"
    assert result.figures[0].layout.title.text.startswith(f"{quantity} Fluctuation - 0 ")
    assert result.figures[1:] == [fit_figure, fit_figure]
