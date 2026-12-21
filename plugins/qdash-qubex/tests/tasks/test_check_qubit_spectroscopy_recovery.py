"""Recovery re-measurements of CheckQubitSpectroscopy when no f01 is detected."""

from __future__ import annotations

import copy
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import InputParameterModel, PostProcessResult, RunParameterModel
from qdash_qubex.tasks._runtime import batch_inputs
from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3PortRestoreError
from qdash_qubex.tasks.cw import check_qubit_spectroscopy
from qdash_qubex.tasks.cw._qubit_spectroscopy.analysis import F01Estimate
from qdash_qubex.tasks.cw._qubit_spectroscopy.recovery import uplifted_readout_amplitude
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

BOX_RANGE = (3.0, 5.75, 0.005)
FULL_BAND = np.arange(*BOX_RANGE)
UPLIFT = 10 ** (5.0 / 20.0)


@dataclass(frozen=True)
class Sweep:
    label: str
    readout_amplitude: float
    start: float

    @property
    def full_band(self) -> bool:
        return self.start == pytest.approx(BOX_RANGE[0])


Rule = Callable[[Sweep], float]


class Sweeps:
    """Records each measured sweep and answers f01 estimates by a per-test rule."""

    def __init__(self, rule: Rule) -> None:
        self.rule = rule
        self.calls: list[Sweep] = []
        self.frequency_ranges: list[np.ndarray] = []
        self._by_figure: dict[int, Sweep] = {}
        # Per-label replacement of the n-th measurement's result; it may raise.
        self.replacements: dict[str, Callable[[int], Any]] = {}

    def measure(self, label: str, readout_amplitude: float, frequency_range: Any) -> Any:
        sweep_values = np.asarray(frequency_range, dtype=float)
        sweep = Sweep(label, float(readout_amplitude), float(sweep_values[0]))
        attempt = sum(call.label == label for call in self.calls)
        self.calls.append(sweep)
        self.frequency_ranges.append(sweep_values)
        replacement = self.replacements.get(label)
        if replacement is not None:
            return replacement(attempt)
        fig = go.Figure()
        self._by_figure[id(fig)] = sweep
        return {"fig": fig}

    def estimate(self, raw_fig: go.Figure, *_args: Any, **_kwargs: Any) -> F01Estimate:
        frequency = self.rule(self._by_figure[id(raw_fig)])
        detected = frequency >= 2.5
        return F01Estimate(
            marked_fig=go.Figure(raw_fig) if detected else None,
            frequency=frequency,
            repr_db=-20.0 if detected else None,
            quality_level=4 if detected else None,
        )


def _install(monkeypatch: pytest.MonkeyPatch, rule: Rule) -> Sweeps:
    sweeps = Sweeps(rule)
    monkeypatch.setattr(check_qubit_spectroscopy, "estimate_f01", sweeps.estimate)
    return sweeps


def _box_experiment(sweeps: Sweeps) -> SimpleNamespace:
    box = SimpleNamespace(traits=SimpleNamespace(default_control_frequency_range=BOX_RANGE))

    def qubit_spectroscopy(label: str, **kwargs: Any) -> dict[str, Any]:
        return sweeps.measure(label, kwargs["readout_amplitude"], kwargs["frequency_range"])

    return SimpleNamespace(
        ctx=SimpleNamespace(
            experiment_system=SimpleNamespace(get_control_box_for_qubit=lambda _label: box)
        ),
        qubit_spectroscopy=qubit_spectroscopy,
    )


def _single_task(
    monkeypatch: pytest.MonkeyPatch,
    sweeps: Sweeps,
    *,
    readout_amplitude: float = 0.0316,
    window: tuple[float, float] | None = (4.0, 4.4),
    run: dict[str, Any] | None = None,
) -> CheckQubitSpectroscopy:
    """A task resolved for qid 0 as the executor would, with a stubbed Qubex session."""
    task = CheckQubitSpectroscopy({"run": run} if run is not None else None)
    task.input_parameters = copy.deepcopy(task.input_parameters)
    task.input_parameters["readout_frequency"].value = 6.0
    task.input_parameters["readout_amplitude"].value = readout_amplitude
    if window is not None:
        task.input_parameters["qubit_frequency_window_min"] = InputParameterModel(
            value=window[0], unit="GHz"
        )
        task.input_parameters["qubit_frequency_window_max"] = InputParameterModel(
            value=window[1], unit="GHz"
        )
    # A batch reads each qubit's stored calibration, never the shared inputs above.
    stored = {
        "readout_frequency": {"value": 6.0, "unit": "GHz"},
        "readout_amplitude": {"value": readout_amplitude, "unit": "a.u."},
    }
    if window is not None:
        stored["qubit_frequency_window_min"] = {"value": window[0], "unit": "GHz"}
        stored["qubit_frequency_window_max"] = {"value": window[1], "unit": "GHz"}
    monkeypatch.setattr(batch_inputs, "stored_calibration", lambda _backend, _qid: stored)
    exp = _box_experiment(sweeps)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, qid: "R" + f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(
        task, "_modified_qubit_readout_frequencies", lambda *args, **kwargs: nullcontext()
    )
    task.resolve_run_parameters(cast("QubexBackend", object()), "0")
    return task


def _run_and_postprocess(task: CheckQubitSpectroscopy) -> Any:
    backend = cast("QubexBackend", object())
    run_result = task.run(backend, "0")
    return run_result, task.postprocess(backend, "exec-1", run_result, "0")


def _fails_on_retry(error: Exception) -> Callable[[int], Any]:
    """A measurement whose first sweep is a figure without f01 and whose retries raise."""

    def measure(attempt: int) -> Any:
        if attempt > 0:
            raise error
        return {"fig": go.Figure()}

    return measure


def _estimate_unknown_figures_as_missed(monkeypatch: pytest.MonkeyPatch, sweeps: Sweeps) -> None:
    """Estimate no f01 on a figure a replacement made, which ``sweeps`` never saw."""
    original_estimate = sweeps.estimate

    def estimate(raw_fig: go.Figure, *args: Any, **kwargs: Any) -> F01Estimate:
        if id(raw_fig) not in sweeps._by_figure:
            return F01Estimate(None, 0.0, None, None)
        return original_estimate(raw_fig, *args, **kwargs)

    monkeypatch.setattr(check_qubit_spectroscopy, "estimate_f01", estimate)


def _assert_keeps_only_the_first_sweep(result: PostProcessResult, first_fig: go.Figure) -> None:
    assert result.validation_error is not None
    assert "instrument timeout" in result.validation_error
    assert result.output_parameters == {}
    assert result.figures == [first_fig]
    assert first_fig.layout.meta["qdash_figure_role"] == "raw"


def _recovers_above(amplitude: float) -> Rule:
    return lambda sweep: 4.124 if sweep.readout_amplitude > amplitude else 0.0


def _recovers_on_full_band(sweep: Sweep) -> float:
    return 4.634 if sweep.full_band else 0.0


class TestUpliftedReadoutAmplitude:
    def test_raises_by_the_offset(self) -> None:
        assert uplifted_readout_amplitude(0.0316, 5.0) == pytest.approx(0.0316 * UPLIFT)

    def test_is_capped_at_one(self) -> None:
        assert uplifted_readout_amplitude(0.8, 5.0) == 1.0

    @pytest.mark.parametrize(
        ("amplitude", "offset_db"), [(0.03, None), (0.03, 0.0), (0.03, -3.0), (1.0, 5.0)]
    )
    def test_skips_without_a_positive_offset_or_headroom(self, amplitude, offset_db) -> None:
        assert uplifted_readout_amplitude(amplitude, offset_db) is None

    def test_a_huge_offset_caps_without_overflow(self) -> None:
        assert uplifted_readout_amplitude(0.03, 10000) == 1.0

    def test_a_subnormal_amplitude_is_raised_without_overflow(self) -> None:
        # 1 / 1e-312 overflows to inf; the log-domain comparison does not.
        assert uplifted_readout_amplitude(1e-312, 6200) == pytest.approx(0.01)

    def test_a_subnormal_amplitude_with_a_huge_offset_caps(self) -> None:
        assert uplifted_readout_amplitude(1e-310, 10000) == 1.0

    @pytest.mark.parametrize("amplitude", [0.0, -0.1, float("nan"), float("inf")])
    def test_skips_an_unusable_amplitude(self, amplitude) -> None:
        assert uplifted_readout_amplitude(amplitude, 5.0) is None


class TestSingleQubitRun:
    def test_a_detected_f01_is_not_remeasured(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 4.2)
        task = _single_task(monkeypatch, sweeps)

        _, result = _run_and_postprocess(task)

        assert len(sweeps.calls) == 1
        assert result.validation_error is None
        assert result.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.2)

    def test_a_missed_f01_is_recovered_at_raised_readout_power(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, _recovers_above(0.0316))
        task = _single_task(monkeypatch, sweeps)

        run_result, result = _run_and_postprocess(task)

        assert [call.readout_amplitude for call in sweeps.calls] == pytest.approx(
            [0.0316, 0.0316 * UPLIFT]
        )
        assert [call.start for call in sweeps.calls] == pytest.approx([4.0, 4.0])
        assert set(run_result.raw_result) == {"Q00"}
        assert result.validation_error is None
        assert result.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.124)
        assert task._search_window("0") == (4.0, 4.4)

    def test_the_raised_readout_amplitude_is_capped_at_one(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, _recovers_above(0.9))
        task = _single_task(monkeypatch, sweeps, readout_amplitude=0.8)

        _, result = _run_and_postprocess(task)

        assert [call.readout_amplitude for call in sweeps.calls] == pytest.approx([0.8, 1.0])
        assert result.validation_error is None

    def test_a_window_miss_is_recovered_on_the_full_band(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, _recovers_on_full_band)
        task = _single_task(monkeypatch, sweeps)

        _, result = _run_and_postprocess(task)

        assert [call.readout_amplitude for call in sweeps.calls] == pytest.approx(
            [0.0316, 0.0316 * UPLIFT, 0.0316 * UPLIFT]
        )
        assert [call.full_band for call in sweeps.calls] == [False, False, True]
        np.testing.assert_allclose(sweeps.frequency_ranges[2], FULL_BAND)
        assert result.validation_error is None
        assert result.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.634)
        assert task._resolved_frequency_ranges["0"] == BOX_RANGE
        assert task._search_window("0") == pytest.approx((3.0, FULL_BAND[-1]))
        assert result.warnings == []
        assert task.run_parameters["frequency_range"].value == BOX_RANGE

    def test_an_in_window_recovery_keeps_the_recorded_window(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, _recovers_above(0.0316))
        task = _single_task(monkeypatch, sweeps)

        _run_and_postprocess(task)

        assert task.run_parameters["frequency_range"].value == (4.0, 4.4, 0.005)

    def test_a_reused_task_forgets_an_earlier_full_band_recovery(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, _recovers_on_full_band)
        task = _single_task(monkeypatch, sweeps)
        _run_and_postprocess(task)
        assert task._search_window("0") == pytest.approx((3.0, FULL_BAND[-1]))

        sweeps.rule = lambda _sweep: 4.2
        task.resolve_run_parameters(cast("QubexBackend", object()), "0")
        _, result = _run_and_postprocess(task)

        assert "0" not in task._full_band_qids
        assert task._search_window("0") == (4.0, 4.4)
        assert task.run_parameters["frequency_range"].value == (4.0, 4.4, 0.005)
        assert result.validation_error is None

    def test_a_result_without_a_figure_fails_cleanly(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 4.2)
        sweeps.replacements["Q00"] = lambda _attempt: {}
        task = _single_task(monkeypatch, sweeps)

        run_result, result = _run_and_postprocess(task)

        assert run_result.raw_result == {}
        assert result.validation_error is not None
        assert "no spectroscopy figure" in result.validation_error
        assert result.figures == []

    def test_postprocess_rejects_a_result_without_a_figure(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 4.2)
        sweeps.replacements["Q00"] = lambda _attempt: {"data": []}
        task = _single_task(
            monkeypatch,
            sweeps,
            run={"retry_readout_power_offset_db": 0.0, "retry_full_band_on_window_miss": False},
        )

        run_result, result = _run_and_postprocess(task)

        assert set(run_result.raw_result) == {"Q00"}
        assert result.validation_error is not None
        assert "no spectroscopy figure" in result.validation_error
        assert result.output_parameters == {}

    def test_the_full_band_retry_uses_the_original_amplitude_without_uplift(
        self, monkeypatch
    ) -> None:
        sweeps = _install(monkeypatch, _recovers_on_full_band)
        task = _single_task(monkeypatch, sweeps, run={"retry_readout_power_offset_db": 0.0})

        _, result = _run_and_postprocess(task)

        assert [call.readout_amplitude for call in sweeps.calls] == pytest.approx([0.0316, 0.0316])
        assert [call.full_band for call in sweeps.calls] == [False, True]
        assert result.validation_error is None

    def test_an_unrecovered_qubit_keeps_its_first_sweep_and_fails(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps)

        run_result, result = _run_and_postprocess(task)

        assert len(sweeps.calls) == 3
        first_fig = run_result.raw_result["Q00"]["fig"]
        assert sweeps._by_figure[id(first_fig)] == sweeps.calls[0]
        assert result.validation_error is not None
        assert task._search_window("0") == (4.0, 4.4)

    def test_an_explicit_frequency_range_is_never_widened(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps, run={"frequency_range": [4.0, 4.4, 0.005]})

        _, result = _run_and_postprocess(task)

        assert [call.full_band for call in sweeps.calls] == [False, False]
        assert [call.start for call in sweeps.calls] == pytest.approx([4.0, 4.0])
        assert result.validation_error is not None

    def test_a_sweep_already_on_the_full_band_is_not_repeated(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps, window=None)

        _run_and_postprocess(task)

        assert [call.full_band for call in sweeps.calls] == [True, True]

    def test_a_failed_retry_keeps_the_first_sweep_for_diagnosis(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        sweeps.replacements["Q00"] = _fails_on_retry(RuntimeError("instrument timeout"))
        _estimate_unknown_figures_as_missed(monkeypatch, sweeps)
        task = _single_task(monkeypatch, sweeps)

        run_result, result = _run_and_postprocess(task)

        assert len(sweeps.calls) == 2
        _assert_keeps_only_the_first_sweep(result, run_result.raw_result["Q00"]["fig"])

    @pytest.mark.parametrize("value", ["false", "False", "0", "no", ""])
    def test_a_string_false_disables_the_full_band_retry(self, monkeypatch, value) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps)
        task.run_parameters["retry_full_band_on_window_miss"] = RunParameterModel(
            value=value, value_type="bool"
        )

        _run_and_postprocess(task)

        assert [call.full_band for call in sweeps.calls] == [False, False]

    @pytest.mark.parametrize("value", ["true", "1", "yes"])
    def test_a_string_true_enables_the_full_band_retry(self, monkeypatch, value) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps)
        task.run_parameters["retry_full_band_on_window_miss"] = RunParameterModel(
            value=value, value_type="bool"
        )

        _run_and_postprocess(task)

        assert [call.full_band for call in sweeps.calls] == [False, False, True]

    def test_an_invalid_full_band_flag_is_rejected(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps)
        task.run_parameters["retry_full_band_on_window_miss"] = RunParameterModel(
            value="sometimes", value_type="bool"
        )

        with pytest.raises(ValueError, match="retry_full_band_on_window_miss"):
            task.run(cast("QubexBackend", object()), "0")

    def test_a_snapshot_without_retry_options_replays_a_single_sweep(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps)
        # A snapshot recorded before the retry options replaces run_parameters without them.
        del task.run_parameters["retry_readout_power_offset_db"]
        del task.run_parameters["retry_full_band_on_window_miss"]

        _, result = _run_and_postprocess(task)

        assert len(sweeps.calls) == 1
        assert result.validation_error is not None

    def test_disabled_retries_measure_once(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(monkeypatch, sweeps, run={"retry_full_band_on_window_miss": False})
        # A blank offset, as a recorded snapshot may carry, skips the readout retry.
        task.run_parameters["retry_readout_power_offset_db"] = RunParameterModel(
            value=None, value_type="float"
        )

        _, result = _run_and_postprocess(task)

        assert len(sweeps.calls) == 1
        assert result.validation_error is not None

    def test_no_readout_headroom_and_no_full_band_measures_once(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        task = _single_task(
            monkeypatch,
            sweeps,
            readout_amplitude=1.0,
            run={"retry_full_band_on_window_miss": False},
        )

        _run_and_postprocess(task)

        assert len(sweeps.calls) == 1


class TestSequentialBatch:
    def test_only_the_failed_qubit_is_remeasured(self, monkeypatch) -> None:
        def rule(sweep: Sweep) -> float:
            if sweep.label == "Q00":
                return 4.2
            return 4.124 if sweep.readout_amplitude > 0.0316 else 0.0

        sweeps = _install(monkeypatch, rule)
        task = _single_task(monkeypatch, sweeps)
        backend = cast("QubexBackend", object())
        task.resolve_run_parameters(backend, "1")

        run_result = task.batch_runner.run(backend, ["0", "1"])

        assert [call.label for call in sweeps.calls] == ["Q00", "Q01", "Q01"]
        assert sweeps.calls[2].readout_amplitude == pytest.approx(0.0316 * UPLIFT)
        assert set(run_result.raw_result) == {"Q00", "Q01"}
        for qid, frequency in (("0", 4.2), ("1", 4.124)):
            result = task.postprocess(backend, "exec-1", run_result, qid)
            assert result.output_parameters["coarse_qubit_frequency"].value == pytest.approx(
                frequency
            )

    def test_a_window_miss_widens_only_the_failed_qubit(self, monkeypatch) -> None:
        def rule(sweep: Sweep) -> float:
            if sweep.label == "Q00":
                return 4.2
            return _recovers_on_full_band(sweep)

        sweeps = _install(monkeypatch, rule)
        task = _single_task(monkeypatch, sweeps)
        backend = cast("QubexBackend", object())
        task.resolve_run_parameters(backend, "1")

        task.batch_runner.run(backend, ["0", "1"])

        assert [(call.label, call.full_band) for call in sweeps.calls] == [
            ("Q00", False),
            ("Q01", False),
            ("Q01", False),
            ("Q01", True),
        ]
        assert task._search_window("0") == (4.0, 4.4)
        assert task._search_window("1") == pytest.approx((3.0, FULL_BAND[-1]))
        assert task.batch_runner.post_run_parameters("0") is None
        widened = task.batch_runner.post_run_parameters("1")
        assert widened is not None
        assert widened["frequency_range"].value == BOX_RANGE
        assert {name: p.value for name, p in widened.items() if name != "frequency_range"} == {
            name: p.value for name, p in task.run_parameters.items() if name != "frequency_range"
        }
        # The shared run parameters still hold the narrowed sweep the batch recorded.
        assert task.run_parameters["frequency_range"].value == (4.0, 4.4, 0.005)

    def test_a_port_restore_failure_aborts_the_batch(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda sweep: 0.0 if sweep.label == "Q01" else 4.2)
        sweeps.replacements["Q01"] = _fails_on_retry(Quel3PortRestoreError("port unit0:tx_p02"))
        _estimate_unknown_figures_as_missed(monkeypatch, sweeps)
        task, backend = _three_qubit_batch(monkeypatch, sweeps)

        with pytest.raises(Quel3PortRestoreError, match="unit0:tx_p02"):
            task.batch_runner.run(backend, ["0", "1", "2"])

        assert [call.label for call in sweeps.calls] == ["Q00", "Q01", "Q01"]


def _three_qubit_batch(monkeypatch: pytest.MonkeyPatch, sweeps: Sweeps) -> tuple[Any, Any]:
    task = _single_task(monkeypatch, sweeps)
    backend = cast("QubexBackend", object())
    for qid in ("1", "2"):
        task.resolve_run_parameters(backend, qid)
    return task, backend


def _assert_only_q01_fails(
    task: CheckQubitSpectroscopy,
    backend: Any,
    run_result: Any,
    *,
    keeps_first_sweep: bool = False,
) -> None:
    expected_labels = {"Q00", "Q01", "Q02"} if keeps_first_sweep else {"Q00", "Q02"}
    assert set(run_result.raw_result) == expected_labels
    for qid in ("0", "2"):
        passed = task.postprocess(backend, "exec-1", run_result, qid)
        assert passed.validation_error is None
        assert passed.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.2)
    failed = task.postprocess(backend, "exec-1", run_result, "1")
    assert failed.validation_error is not None
    assert failed.validation_error.startswith("CheckQubitSpectroscopy for Q01")
    assert failed.output_parameters == {}
    if keeps_first_sweep:
        assert failed.figures == [run_result.raw_result["Q01"]["fig"]]
    else:
        assert failed.figures == []


class TestFailureIsolation:
    def test_a_result_without_a_figure_fails_only_its_qubit(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 4.2)
        sweeps.replacements["Q01"] = lambda _attempt: {}
        task, backend = _three_qubit_batch(monkeypatch, sweeps)

        run_result = task.batch_runner.run(backend, ["0", "1", "2"])

        assert [call.label for call in sweeps.calls] == ["Q00", "Q01", "Q02"]
        _assert_only_q01_fails(task, backend, run_result)

    def test_an_estimator_error_fails_only_its_qubit(self, monkeypatch) -> None:
        def rule(sweep: Sweep) -> float:
            if sweep.label == "Q01":
                raise RuntimeError("estimator exploded")
            return 4.2

        sweeps = _install(monkeypatch, rule)
        task, backend = _three_qubit_batch(monkeypatch, sweeps)

        run_result = task.batch_runner.run(backend, ["0", "1", "2"])

        _assert_only_q01_fails(task, backend, run_result, keeps_first_sweep=True)
        assert "estimator exploded" in task._qubit_errors["1"]

    def test_a_retry_measurement_error_fails_only_its_qubit(self, monkeypatch) -> None:
        def rule(sweep: Sweep) -> float:
            return 0.0 if sweep.label == "Q01" else 4.2

        sweeps = _install(monkeypatch, rule)
        task, backend = _three_qubit_batch(monkeypatch, sweeps)
        _estimate_unknown_figures_as_missed(monkeypatch, sweeps)
        sweeps.replacements["Q01"] = _fails_on_retry(RuntimeError("instrument timeout"))

        run_result = task.batch_runner.run(backend, ["0", "1", "2"])

        assert [call.label for call in sweeps.calls] == ["Q00", "Q01", "Q01", "Q02"]
        _assert_only_q01_fails(task, backend, run_result, keeps_first_sweep=True)
        assert "instrument timeout" in task._qubit_errors["1"]
        _assert_keeps_only_the_first_sweep(
            task.postprocess(backend, "exec-1", run_result, "1"),
            run_result.raw_result["Q01"]["fig"],
        )

    def test_a_later_success_clears_an_earlier_failure(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 4.2)
        sweeps.replacements["Q00"] = lambda _attempt: {}
        task = _single_task(monkeypatch, sweeps)
        _run_and_postprocess(task)

        del sweeps.replacements["Q00"]
        _, result = _run_and_postprocess(task)

        assert result.validation_error is None


def _executor(state_manager: MagicMock) -> Any:
    from qdash.workflow.engine.task.executor import TaskExecutor

    return TaskExecutor(
        state_manager=state_manager,
        calib_dir="/tmp/calib",
        execution_id="exec-1",
        task_manager_id="tm-1",
        result_processor=MagicMock(),
        data_saver=MagicMock(),
    )


def _recorded_ranges(state_manager: MagicMock) -> list[tuple[str, Any]]:
    return [
        (call.args[3], tuple(call.args[1]["frequency_range"]["value"]))
        for call in state_manager.put_run_parameters.call_args_list
    ]


class TestRecordedFrequencyRange:
    """The execution record names the sweep that found f01, through TaskExecutor."""

    def _stub_executor_hooks(self, monkeypatch, task: CheckQubitSpectroscopy) -> None:
        def load_from_db(_backend: object, _qid: str) -> None:
            task.input_parameters["readout_frequency"].value = 6.0
            task.input_parameters["readout_amplitude"].value = 0.0316

        monkeypatch.setattr(task, "_load_parameters_from_db", load_from_db)
        monkeypatch.setattr(task, "_restore_calibration_context", lambda _backend, _qid: None)
        monkeypatch.setattr(task, "extract_raw_data", lambda _run_result: [])
        monkeypatch.setattr(
            task,
            "extract_batch_raw_data",
            lambda _backend, _run_result, qids: {qid: [] for qid in qids},
        )
        monkeypatch.setattr(
            task, "postprocess", lambda *_args, **_kwargs: PostProcessResult(output_parameters={})
        )

    def test_execute_records_the_full_band_a_single_qubit_retry_found(self, monkeypatch) -> None:
        from qdash.datamodel.task import QubitTaskModel, TaskStatusModel

        sweeps = _install(monkeypatch, _recovers_on_full_band)
        task = _single_task(monkeypatch, sweeps)
        self._stub_executor_hooks(monkeypatch, task)
        state_manager = MagicMock()
        state_manager.get_task.return_value = QubitTaskModel(
            name=task.name, qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
        )

        _executor(state_manager).execute(task, cast("Any", object()), "0")

        assert _recorded_ranges(state_manager) == [("0", (4.0, 4.4, 0.005)), ("0", BOX_RANGE)]

    def test_execute_batch_re_records_only_the_widened_qubit(self, monkeypatch) -> None:
        from qdash.datamodel.task import QubitTaskModel, TaskStatusModel

        def rule(sweep: Sweep) -> float:
            return 4.2 if sweep.label == "Q00" else _recovers_on_full_band(sweep)

        sweeps = _install(monkeypatch, rule)
        task = _single_task(monkeypatch, sweeps)
        self._stub_executor_hooks(monkeypatch, task)
        state_manager = MagicMock()
        state_manager.get_task.side_effect = lambda _name, _type, qid: QubitTaskModel(
            name=task.name, qid=qid, task_id=f"task-{qid}", status=TaskStatusModel.RUNNING
        )

        _executor(state_manager).execute_batch(task, cast("Any", object()), ["0", "1"])

        assert _recorded_ranges(state_manager) == [
            ("0", (4.0, 4.4, 0.005)),
            ("1", (4.0, 4.4, 0.005)),
            ("1", BOX_RANGE),
        ]


class FakeBackend:
    def __init__(self, exp: Any) -> None:
        self.exp = exp
        self.config: dict[str, Any] = {}

    def get_instance(self) -> Any:
        return self.exp

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        return MuxMapping.legacy()


def _calibration(qid: str) -> dict[str, Any]:
    index = int(qid)
    return {
        "readout_frequency": {"value": 10.0 + 0.05 * index, "unit": "GHz"},
        "readout_amplitude": {"value": 0.01 * (index + 1), "unit": "a.u."},
        "qubit_frequency_window_min": {"value": 4.0 + 0.1 * index, "unit": "GHz"},
        "qubit_frequency_window_max": {"value": 4.4 + 0.1 * index, "unit": "GHz"},
    }


def _multiplexed(monkeypatch: pytest.MonkeyPatch, sweeps: Sweeps) -> tuple[Any, list[list[str]]]:
    task = CheckQubitSpectroscopy()
    task.run_parameters["multiplex_qubits"] = RunParameterModel(value=True, value_type="bool")
    calibrations = {qid: _calibration(qid) for qid in ("0", "1", "2", "3")}
    monkeypatch.setattr(
        batch_inputs, "stored_calibration", lambda _backend, qid: calibrations.get(qid, {})
    )
    targets_per_call: list[list[str]] = []

    def shim(_exp: Any, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        targets_per_call.append(list(targets))
        return {
            label: sweeps.measure(
                label, kwargs["readout_amplitudes"][label], kwargs["frequency_ranges"][label]
            )
            for label in targets
        }

    monkeypatch.setattr(check_qubit_spectroscopy, "multiplexed_multi_qubit_spectroscopy", shim)
    exp = _box_experiment(sweeps)
    exp.get_qubit_label = lambda qid: f"Q{qid:02d}"
    exp.get_resonator_label = lambda qid: "R" + f"Q{qid:02d}"
    exp.calib_note = SimpleNamespace(save=lambda: None)
    return (task, FakeBackend(exp)), targets_per_call


class TestMultiplexedBatch:
    def test_only_the_failed_qubit_is_remeasured_alone(self, monkeypatch) -> None:
        def rule(sweep: Sweep) -> float:
            if sweep.label != "Q01":
                return 4.3
            return _recovers_on_full_band(sweep)

        sweeps = _install(monkeypatch, rule)
        (task, backend), targets_per_call = _multiplexed(monkeypatch, sweeps)
        qids = ["0", "1", "2", "3"]
        for qid in qids:
            task.batch_runner.prepare_inputs(cast("QubexBackend", backend), qid)
            task.resolve_run_parameters(cast("QubexBackend", backend), qid)

        run_result = task.batch_runner.run(cast("QubexBackend", backend), qids)

        assert targets_per_call == [["Q00", "Q01", "Q02", "Q03"], ["Q01"], ["Q01"]]
        retries = [call for call in sweeps.calls if call.label == "Q01"][1:]
        assert [call.readout_amplitude for call in retries] == pytest.approx(
            [0.02 * UPLIFT, 0.02 * UPLIFT]
        )
        assert [call.full_band for call in retries] == [False, True]
        assert task._search_window("1") == pytest.approx((3.0, FULL_BAND[-1]))
        assert task._search_window("0") == (4.0, 4.4)
        result = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "1")
        assert result.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.634)

    def test_a_qubit_missing_from_the_shim_result_fails_alone(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 4.3)
        sweeps.replacements["Q01"] = lambda _attempt: {}
        (task, backend), targets_per_call = _multiplexed(monkeypatch, sweeps)
        qids = ["0", "1", "2", "3"]
        for qid in qids:
            task.batch_runner.prepare_inputs(cast("QubexBackend", backend), qid)
            task.resolve_run_parameters(cast("QubexBackend", backend), qid)

        run_result = task.batch_runner.run(cast("QubexBackend", backend), qids)

        assert targets_per_call == [["Q00", "Q01", "Q02", "Q03"]]
        assert set(run_result.raw_result) == {"Q00", "Q02", "Q03"}
        failed = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "1")
        assert failed.validation_error is not None
        assert failed.figures == []
        for qid in ("0", "2", "3"):
            passed = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, qid)
            assert passed.validation_error is None

    def test_disabled_retries_measure_each_mux_once(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda _sweep: 0.0)
        (task, backend), targets_per_call = _multiplexed(monkeypatch, sweeps)
        task.run_parameters["retry_readout_power_offset_db"] = RunParameterModel(
            value=None, value_type="float"
        )
        task.run_parameters["retry_full_band_on_window_miss"] = RunParameterModel(
            value=False, value_type="bool"
        )
        qids = ["0", "1", "2", "3"]
        for qid in qids:
            task.batch_runner.prepare_inputs(cast("QubexBackend", backend), qid)
            task.resolve_run_parameters(cast("QubexBackend", backend), qid)

        task.batch_runner.run(cast("QubexBackend", backend), qids)

        assert targets_per_call == [["Q00", "Q01", "Q02", "Q03"]]

    def test_a_failed_retry_keeps_the_first_multiplexed_sweep(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda sweep: 0.0 if sweep.label == "Q01" else 4.3)
        sweeps.replacements["Q01"] = _fails_on_retry(RuntimeError("instrument timeout"))
        _estimate_unknown_figures_as_missed(monkeypatch, sweeps)
        (task, backend), targets_per_call = _multiplexed(monkeypatch, sweeps)
        qids = ["0", "1", "2", "3"]
        for qid in qids:
            task.batch_runner.prepare_inputs(cast("QubexBackend", backend), qid)
            task.resolve_run_parameters(cast("QubexBackend", backend), qid)

        run_result = task.batch_runner.run(cast("QubexBackend", backend), qids)

        assert targets_per_call == [["Q00", "Q01", "Q02", "Q03"], ["Q01"]]
        assert set(run_result.raw_result) == {"Q00", "Q01", "Q02", "Q03"}
        _assert_keeps_only_the_first_sweep(
            task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, "1"),
            run_result.raw_result["Q01"]["fig"],
        )
        for qid in ("0", "2", "3"):
            passed = task.postprocess(cast("QubexBackend", backend), "exec-1", run_result, qid)
            assert passed.validation_error is None

    def test_a_port_restore_failure_aborts_the_multiplexed_batch(self, monkeypatch) -> None:
        sweeps = _install(monkeypatch, lambda sweep: 0.0 if sweep.label == "Q01" else 4.3)
        sweeps.replacements["Q01"] = _fails_on_retry(Quel3PortRestoreError("port unit0:tx_p02"))
        _estimate_unknown_figures_as_missed(monkeypatch, sweeps)
        (task, backend), targets_per_call = _multiplexed(monkeypatch, sweeps)
        qids = ["0", "1", "2", "3"]
        for qid in qids:
            task.batch_runner.prepare_inputs(cast("QubexBackend", backend), qid)
            task.resolve_run_parameters(cast("QubexBackend", backend), qid)

        with pytest.raises(Quel3PortRestoreError, match="unit0:tx_p02"):
            task.batch_runner.run(cast("QubexBackend", backend), qids)

        assert targets_per_call == [["Q00", "Q01", "Q02", "Q03"], ["Q01"]]
