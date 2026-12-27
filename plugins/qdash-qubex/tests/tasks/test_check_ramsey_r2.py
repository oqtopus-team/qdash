"""CheckRamsey reports the R² of the fringe it publishes, and never a bool as a fit."""

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.plugin_sdk import PostProcessResult, RunResult
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend

BOOL_R2 = [True, False, np.True_, np.False_]
X_FREQUENCY = 4.9985
Y_FREQUENCY = 4.9975


class _Fringe:
    """One Ramsey fringe as Qubex returns it; the refit is skipped as a figure failure."""

    def __init__(self, r2: Any, bare_freq: float) -> None:
        self.r2 = r2
        self.t2 = 20_000.0
        self.ramsey_freq = 0.0015
        self.bare_freq = bare_freq
        self.data = [0.0, 1.0]

    def fit(self, **_kwargs: Any) -> Any:
        raise RuntimeError("no refit in this test")


def _raw(x_r2: Any, y_r2: Any) -> dict[str, Any]:
    x = {} if x_r2 is None else {"Q00": _Fringe(x_r2, X_FREQUENCY)}
    y = {} if y_r2 is None else {"Q00": _Fringe(y_r2, Y_FREQUENCY)}
    return {"x": SimpleNamespace(data=x), "y": SimpleNamespace(data=y)}


def _postprocess(
    monkeypatch: pytest.MonkeyPatch, raw: dict[str, Any]
) -> tuple[CheckRamsey, PostProcessResult]:
    task = CheckRamsey()
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(CheckRamsey, "make_figure", lambda *_args: go.Figure())
    backend = cast("QubexBackend", SimpleNamespace())
    return task, task.postprocess(backend, "0", RunResult(raw_result=raw))


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
@pytest.mark.parametrize("other_r2", [0.1, 0.95])
def test_a_boolean_x_r2_never_wins_over_a_numeric_y_fringe(
    monkeypatch: pytest.MonkeyPatch, flag: Any, other_r2: float
) -> None:
    # float(True) is 1.0, which would win the comparison and pass as a perfect fit.
    _, post = _postprocess(monkeypatch, _raw(flag, other_r2))

    assert post.quality_metrics == {"r2": other_r2}
    assert post.output_parameters["qubit_frequency"].value == pytest.approx(Y_FREQUENCY)


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_a_boolean_y_r2_never_wins_over_a_numeric_x_fringe(
    monkeypatch: pytest.MonkeyPatch, flag: Any
) -> None:
    _, post = _postprocess(monkeypatch, _raw(0.2, flag))

    assert post.quality_metrics == {"r2": 0.2}
    assert post.output_parameters["qubit_frequency"].value == pytest.approx(X_FREQUENCY)


@pytest.mark.parametrize(
    ("x_r2", "y_r2"),
    [
        *((flag, flag) for flag in BOOL_R2),
        *((flag, None) for flag in BOOL_R2),
        *((None, flag) for flag in BOOL_R2),
    ],
    ids=repr,
)
def test_a_ramsey_without_a_numeric_r2_is_refused(
    monkeypatch: pytest.MonkeyPatch, x_r2: Any, y_r2: Any
) -> None:
    _, post = _postprocess(monkeypatch, _raw(x_r2, y_r2))

    assert post.quality_metrics == {}
    assert post.validation_error == "CheckRamsey R² value is not finite: nan"


def test_the_reported_r2_is_the_published_fringes(monkeypatch: pytest.MonkeyPatch) -> None:
    task, post = _postprocess(monkeypatch, _raw(0.9, 0.95))

    assert post.quality_metrics == {"r2": 0.95}
    assert post.output_parameters["qubit_frequency"].value == pytest.approx(Y_FREQUENCY)
    backend = cast("QubexBackend", SimpleNamespace())
    assert task.fit_r2(backend, "0", _raw(0.9, 0.95)) == 0.95


def test_a_tie_keeps_the_x_fringe(monkeypatch: pytest.MonkeyPatch) -> None:
    _, post = _postprocess(monkeypatch, _raw(0.95, 0.95))

    assert post.quality_metrics == {"r2": 0.95}
    assert post.output_parameters["qubit_frequency"].value == pytest.approx(X_FREQUENCY)
