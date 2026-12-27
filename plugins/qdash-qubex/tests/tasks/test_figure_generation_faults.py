"""A plotting error keeps a task's analysis, validation and calibration-note decision."""

from __future__ import annotations

import copy
import math
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock, patch

import plotly.graph_objects as go
import pytest
from qubex.analysis.fit_result import FitResult, FitStatus
from test_check_resonator_qubit_mapping import FakeExperiment as MappingExperiment
from test_check_resonator_qubit_mapping import _make_task as make_mapping_task
from test_cr_zx90_controls import (
    LABEL,
    PRIOR_ENTRY,
    FakeZX90Qubex,
    _backend,
    _cr_exp,
    _cr_task,
    _note,
    _zx90_exp,
    _zx90_task,
)
from typing_extensions import override

import qdash_qubex.tasks.one_qubit_coarse.check_rabi as check_rabi_module
from qdash.plugin_sdk import InputParameterModel, RunResult
from qdash.plugin_sdk.figures import figure_role_suffix
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency import Peak, Resonance
from qdash_qubex.tasks._runtime.figures import FIGURE_GENERATION_FAILED, build_figures
from qdash_qubex.tasks.cw import check_resonator_qubit_mapping
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import CheckResonatorSpectroscopy
from qdash_qubex.tasks.measurement.readout_classification import ReadoutClassification
from qdash_qubex.tasks.one_qubit_coarse import check_t1_average, check_t2_echo_average
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_t1_average import CheckT1Average
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo_average import CheckT2EchoAverage
from qdash_qubex.tasks.two_qubit.check_zx90 import CheckZX90

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.plugin_sdk import PostProcessResult
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks.two_qubit.check_cross_resonance import CheckCrossResonance
    from qdash_qubex.tasks.two_qubit.create_zx90 import CreateZX90


def _plot_error(*_args: Any, **_kwargs: Any) -> Any:
    msg = "plotting backend exploded"
    raise RuntimeError(msg)


def _figure_warning_codes(result: PostProcessResult) -> list[str]:
    return [w.code for w in result.warnings if w.code == FIGURE_GENERATION_FAILED]


def _role(figure: go.Figure) -> str:
    return figure_role_suffix(figure)


def test_build_figures_returns_figures_without_warnings() -> None:
    figure = go.Figure()

    assert build_figures(lambda: [figure], task_name="CheckT1", qid="0") == ([figure], [])


def test_build_figures_turns_an_error_into_a_warning() -> None:
    figures, warnings = build_figures(_plot_error, task_name="CheckT1", qid="3")

    assert figures == []
    assert [w.code for w in warnings] == [FIGURE_GENERATION_FAILED]
    assert "CheckT1 figures for qid=3" in warnings[0].message
    assert "RuntimeError: plotting backend exploded" in warnings[0].message


def _resonator_postprocess(monkeypatch: pytest.MonkeyPatch, failing: str) -> PostProcessResult:
    task = CheckResonatorSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    monkeypatch.setattr(task, "_bare_shift_estimator_type", "config")
    raw_fig = go.Figure(
        data=[
            go.Heatmap(
                x=[6.0, 6.1, 6.2, 6.3],
                y=[-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0],
                z=[[0.0, 0.0, 0.0, 0.0] for _ in range(8)],
            )
        ]
    )
    resonances = [
        Resonance(high_power_peaks=None, low_power_peak=Peak(x=i, y=6, prominence=1.0))
        for i in range(4)
    ]
    module = "qdash_qubex.tasks.cw.check_resonator_spectroscopy"
    monkeypatch.setattr(f"{module}.{failing}", _plot_error)
    with (
        patch.object(task, "_prepare_analysis_figure", return_value=raw_fig),
        patch(
            f"{module}.estimate_resonator_frequency_from_figure",
            return_value=(resonances, [], [6.0, 6.1, 6.2, 6.3]),
        ),
        patch(f"{module}.estimate_minimum_usable_power", return_value=-40.0),
    ):
        return task.postprocess(MagicMock(), "1", RunResult(raw_result={"fig": raw_fig}))


@pytest.mark.parametrize("failing", ["create_marked_figure", "annotate_resonator_assignments"])
def test_resonator_spectroscopy_keeps_outputs_when_marking_fails(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    result = _resonator_postprocess(monkeypatch, failing)

    assert result.validation_error is None
    assert result.output_parameters["resonator_frequency"].value == 6.3
    assert result.output_parameters["optimal_power"].value == -35.0
    assert _figure_warning_codes(result) == [FIGURE_GENERATION_FAILED]
    assert [_role(figure) for figure in result.figures] == ["raw"]


def _qubit_spectroscopy_postprocess(
    monkeypatch: pytest.MonkeyPatch, *, frequency: float, **failing: Any
) -> PostProcessResult:
    task = CheckQubitSpectroscopy()
    raw_fig = go.Figure(go.Heatmap(x=[4.0, 4.1], y=[-20.0, -10.0], z=[[0.0, 1.0], [1.0, 0.0]]))
    freq_result = SimpleNamespace(
        f01=SimpleNamespace(frequency=frequency, repr_db=-20.0, quality_level=4),
        f12=None,
        anharmonicity=None,
    )
    analysis = "qdash_qubex.tasks.cw._qubit_spectroscopy.analysis"
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(
        f"{analysis}.estimate_qubit_frequency_from_figure", lambda *_a, **_k: freq_result
    )
    monkeypatch.setattr(
        f"{analysis}.create_qubit_marked_figure",
        failing.get("create_qubit_marked_figure", lambda fig, *_a, **_k: go.Figure(fig)),
    )
    if "mark_coarse_control_amplitude" in failing:
        monkeypatch.setattr(
            "qdash_qubex.tasks.cw.check_qubit_spectroscopy.mark_coarse_control_amplitude",
            failing["mark_coarse_control_amplitude"],
        )
    return task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"fig": raw_fig}}),
    )


@pytest.mark.parametrize("failing", ["create_qubit_marked_figure", "mark_coarse_control_amplitude"])
def test_qubit_spectroscopy_keeps_f01_when_marking_fails(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    result = _qubit_spectroscopy_postprocess(monkeypatch, frequency=4.321, **{failing: _plot_error})

    assert result.validation_error is None
    assert result.output_parameters["coarse_qubit_frequency"].value == 4.321
    assert result.output_parameters["coarse_control_amplitude"].value == pytest.approx(
        10 ** (-10 / 20)
    )
    assert _figure_warning_codes(result) == [FIGURE_GENERATION_FAILED]
    assert [_role(figure) for figure in result.figures] == ["raw"]


def test_qubit_spectroscopy_still_rejects_low_f01_when_marking_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _qubit_spectroscopy_postprocess(
        monkeypatch, frequency=0.5, create_qubit_marked_figure=_plot_error
    )

    assert result.validation_error is not None
    assert "Qubit frequency too low" in result.validation_error
    assert result.output_parameters == {}
    assert _figure_warning_codes(result) == [FIGURE_GENERATION_FAILED]
    assert [_role(figure) for figure in result.figures] == ["raw"]


class _RabiData:
    data: ClassVar = {"iq": [0.0, 1.0]}

    def fit(self) -> FitResult:
        return FitResult(
            FitStatus.SUCCESS,
            data={"amplitude_err": 0.0, "frequency_err": 0.0, "phase_err": 0.0, "offset_err": 0.0},
            figure=go.Figure(),
        )


@pytest.mark.parametrize(("frequency", "rejected"), [(0.02, False), (math.nan, True)])
def test_rabi_keeps_outputs_and_validation_when_iq_plot_fails(
    monkeypatch: pytest.MonkeyPatch, frequency: float, rejected: bool
) -> None:
    task = check_rabi_module.CheckRabi()
    task.input_parameters["control_amplitude"] = InputParameterModel(value=0.0125, unit="a.u.")
    monkeypatch.setattr(check_rabi_module, "IQPlotter", _plot_error)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q01")
    store_rabi_params = MagicMock()
    exp = SimpleNamespace(
        state_centers={}, ctx=SimpleNamespace(store_rabi_params=store_rabi_params)
    )
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "save_calibration", MagicMock())
    rabi_params = SimpleNamespace(
        amplitude=1.0,
        frequency=frequency,
        phase=0.0,
        offset=0.0,
        angle=math.pi,
        noise=0.0,
        distance=1.0,
        r2=0.95,
        reference_phase=0.0,
    )
    raw_result = SimpleNamespace(data={"Q01": _RabiData()}, rabi_params={"Q01": rabi_params})

    result = task.postprocess(
        cast("QubexBackend", SimpleNamespace()),
        "1",
        RunResult(raw_result=raw_result),
    )

    assert result.figures == []
    assert _figure_warning_codes(result) == [FIGURE_GENERATION_FAILED]
    # A rejected result stores no outputs.
    assert ("rabi_amplitude" in result.output_parameters) is not rejected
    if not rejected:
        assert result.output_parameters["rabi_amplitude"].value == 1.0
    assert (result.validation_error is not None) is rejected
    # Accepted Rabi parameters are stored before the figures are drawn.
    assert store_rabi_params.called is not rejected


def _run_with_broken_figures(
    task: CreateZX90 | CheckCrossResonance,
    exp: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    drop_key: str | None = None,
) -> tuple[PostProcessResult, MagicMock]:
    save = MagicMock()
    monkeypatch.setattr(task, "save_calibration", save)
    backend = _backend(exp)
    run_result = task.run(backend, "0-1")
    if drop_key is not None:
        del run_result.raw_result[drop_key]
    return task.postprocess(backend, "0-1", run_result), save


def test_cross_resonance_saves_a_valid_fit_when_plotting_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _cr_task()
    monkeypatch.setattr(task, "_plot_coeffs_history", _plot_error)

    post, save = _run_with_broken_figures(task, _cr_exp(_note(tmp_path)), monkeypatch)

    assert post.validation_error is None
    assert post.output_parameters["cr_amplitude"].value == 0.4
    assert post.figures == []
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    save.assert_called_once()


def test_cross_resonance_puts_a_rejected_fit_back_when_plotting_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = _note(tmp_path)
    task = _cr_task()
    monkeypatch.setattr(task, "_plot_coeffs_history", _plot_error)

    post, save = _run_with_broken_figures(task, _cr_exp(note, cr_amplitude=math.nan), monkeypatch)

    assert post.validation_error is not None
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    save.assert_not_called()
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY


def test_zx90_saves_a_valid_fit_when_figures_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = _note(tmp_path)
    task = _zx90_task(run={"adiabatic_safe_factor": 1.0, "amplitude_range": [0.8, 1.0, 10]})
    exp = _zx90_exp(note, FakeZX90Qubex(note, [{"root": 1.0}]))

    post, save = _run_with_broken_figures(task, exp, monkeypatch, drop_key="rough_figures")

    assert post.validation_error is None
    assert post.output_parameters["cr_amplitude"].value == 1.0
    assert post.figures == []
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    save.assert_called_once()


def test_zx90_puts_a_rejected_fit_back_when_figures_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = _note(tmp_path)
    exp = _zx90_exp(note, FakeZX90Qubex(note, [{"root": math.nan}]))

    post, save = _run_with_broken_figures(_zx90_task(), exp, monkeypatch, drop_key="n1")

    assert post.validation_error is not None
    assert "found no root" in post.validation_error
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    save.assert_not_called()
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY


def test_resonator_qubit_mapping_publishes_when_the_grid_figure_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task, backend = make_mapping_task(monkeypatch, MappingExperiment())
    monkeypatch.setattr(check_resonator_qubit_mapping, "mapping_figure", _plot_error)

    run_result = task.run(backend, "0")

    assert run_result.raw_result["mapping"].mapped_qids == ("0", "1", "2", "3")
    for qid in ("0", "1", "2", "3"):
        result = task.postprocess(backend, qid, run_result)
        assert result.validation_error is None
        assert result.output_parameters["resonator_frequency"].value is not None
        assert result.figures == []
        assert _figure_warning_codes(result) == [FIGURE_GENERATION_FAILED]


class _ClassificationResult(dict[str, Any]):
    """Qubex readout-classification result: a mapping that also carries figures."""

    figures: ClassVar[dict[str, go.Figure]] = {
        "Q00_prepared_0": go.Figure(),
        "Q00_prepared_1": go.Figure(),
    }


@pytest.mark.parametrize(("fidelity_0", "rejected"), [(0.97, False), (1.5, True)])
def test_readout_classification_keeps_fidelities_when_the_section_plot_fails(
    monkeypatch: pytest.MonkeyPatch, fidelity_0: float, rejected: bool
) -> None:
    task = ReadoutClassification()
    monkeypatch.setattr(task, "get_experiment", lambda _backend: SimpleNamespace())
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "plot_section_from_result", _plot_error)
    result = _ClassificationResult(
        average_readout_fidelity={"Q00": 0.95},
        readout_fidelities={"Q00": [fidelity_0, 0.93]},
    )

    post = task.postprocess(
        cast("QubexBackend", SimpleNamespace()), "0", RunResult(raw_result=result)
    )

    assert post.figures == []
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    assert (post.validation_error is not None) is rejected
    if rejected:
        assert post.output_parameters == {}
    else:
        assert post.output_parameters["average_readout_fidelity"].value == 0.95


class _FiglessZX90Qubex(FakeZX90Qubex):
    """``calibrate_zx90`` whose result carries no ``fig`` in n1, n3, or the final fit."""

    @override
    def __call__(self, control: str, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().__call__(control, target, **kwargs)
        for payload in (result, result["n1"], result["n3"]):
            del payload["fig"]
        return result


def test_zx90_run_without_figures_keeps_a_valid_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = _note(tmp_path)
    task = _zx90_task(run={"adiabatic_safe_factor": 1.0, "amplitude_range": [0.8, 1.0, 10]})
    exp = _zx90_exp(note, _FiglessZX90Qubex(note, [{"root": 1.0}]))

    post, save = _run_with_broken_figures(task, exp, monkeypatch)

    assert post.validation_error is None
    assert post.output_parameters["cr_amplitude"].value == 1.0
    assert post.figures == []
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    assert "(n1, n3, fig)" in post.warnings[0].message
    save.assert_called_once()


def test_zx90_run_without_figures_still_puts_a_rejected_fit_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = _note(tmp_path)
    exp = _zx90_exp(note, _FiglessZX90Qubex(note, [{"root": math.nan}]))

    post, save = _run_with_broken_figures(_zx90_task(), exp, monkeypatch)

    assert post.validation_error is not None
    assert "found no root" in post.validation_error
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    save.assert_not_called()
    assert note.get_cr_param(LABEL) == PRIOR_ENTRY


class _RamseyAxis:
    """Ramsey data whose run-time fit succeeded; ``refit`` stands in for ``fit()``."""

    def __init__(self, refit: Callable[..., Any], r2: float) -> None:
        self._refit = refit
        self.r2 = r2
        self.t2 = 20_000.0
        self.ramsey_freq = 0.0015
        self.bare_freq = 4.9985
        self.data = [0.0, 1.0]

    def fit(self, **kwargs: Any) -> Any:
        return self._refit(**kwargs)


def _ramsey_postprocess(
    monkeypatch: pytest.MonkeyPatch, refit: Callable[..., Any]
) -> PostProcessResult:
    # No Prefect run context: CheckRamsey must log through run_logger's fallback.
    task = CheckRamsey()
    monkeypatch.setattr(task, "get_experiment", lambda _backend: SimpleNamespace())
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    raw = {
        "x": SimpleNamespace(data={"Q00": _RamseyAxis(refit, r2=0.98)}),
        "y": SimpleNamespace(data={"Q00": _RamseyAxis(refit, r2=0.95)}),
    }
    return task.postprocess(cast("QubexBackend", SimpleNamespace()), "0", RunResult(raw_result=raw))


def test_ramsey_publishes_the_run_fit_when_the_refit_cannot_render(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def refit(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return _plot_error()

    xy_figure = go.Figure()
    monkeypatch.setattr(CheckRamsey, "make_figure", lambda *_args: xy_figure)

    post = _ramsey_postprocess(monkeypatch, refit)

    assert calls == [{"plot": False}, {"plot": False}]
    outputs = post.output_parameters
    assert outputs["ramsey_frequency"].value == pytest.approx(1.5)
    assert outputs["ramsey_frequency"].error is None
    assert outputs["qubit_frequency"].value == pytest.approx(4.9985)
    assert outputs["t2_star"].value == pytest.approx(20.0)
    assert outputs["t2_star"].error is None
    assert post.figures == [xy_figure]
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED] * 2
    assert post.raw_data == [[0.0, 1.0]]


def test_ramsey_keeps_fit_values_when_the_xy_figure_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fit = {"f": 0.0016, "f_err": 0.00001, "tau_err": 500.0, "fig": go.Figure()}
    monkeypatch.setattr(CheckRamsey, "make_figure", _plot_error)

    post = _ramsey_postprocess(monkeypatch, lambda **_kwargs: fit)

    assert post.output_parameters["ramsey_frequency"].value == pytest.approx(1.6)
    assert post.output_parameters["ramsey_frequency"].error == pytest.approx(0.01)
    assert post.output_parameters["t2_star"].error == pytest.approx(0.5)
    assert post.figures == []
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]


class _CoherenceRepeat:
    def __init__(self, fit: Callable[[], Any]) -> None:
        self.data = {"Q00": SimpleNamespace(fit=fit)}


@pytest.mark.parametrize(
    ("task_cls", "module", "prefix", "average_name"),
    [
        (CheckT1Average, check_t1_average, "t1", "t1_average"),
        (CheckT2EchoAverage, check_t2_echo_average, "t2", "t2_echo_average"),
    ],
)
@pytest.mark.parametrize("failing", ["fluctuation", "fit"])
def test_repeated_coherence_keeps_the_average_when_a_figure_fails(
    monkeypatch: pytest.MonkeyPatch,
    task_cls: type[CheckT1Average | CheckT2EchoAverage],
    module: Any,
    prefix: str,
    average_name: str,
    failing: str,
) -> None:
    task = task_cls()
    monkeypatch.setattr(task, "get_experiment", lambda _backend: SimpleNamespace())
    fit_figure = go.Figure()
    if failing == "fluctuation":
        monkeypatch.setattr(module, "make_fluctuation_figure", _plot_error)
        repeats = [_CoherenceRepeat(lambda: {"fig": fit_figure}) for _ in range(3)]
    else:
        repeats = [_CoherenceRepeat(_plot_error) for _ in range(3)]
    raw = {
        f"{prefix}_values": [10.0, 12.0, 14.0],
        f"{prefix}_err_values": [0.5, 0.5, 0.5],
        "r2_values": [0.99, 0.98, 0.97],
        "results": repeats,
        "label": "Q00",
    }

    post = task.postprocess(cast("QubexBackend", SimpleNamespace()), "0", RunResult(raw_result=raw))

    assert post.output_parameters[average_name].value == pytest.approx(12.0)
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
    assert len(post.figures) == (3 if failing == "fluctuation" else 1)


def test_check_zx90_keeps_its_outputs_when_plotting_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = CheckZX90()
    exp = SimpleNamespace(get_qubit_label=lambda q: f"Q0{q}")
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    data = SimpleNamespace(plot=_plot_error)
    raw = SimpleNamespace(data={"Q00": data, "Q01": data})

    post = task.postprocess(
        cast("QubexBackend", SimpleNamespace()), "0-1", RunResult(raw_result=raw)
    )

    assert post.validation_error is None
    assert post.figures == []
    assert _figure_warning_codes(post) == [FIGURE_GENERATION_FAILED]
