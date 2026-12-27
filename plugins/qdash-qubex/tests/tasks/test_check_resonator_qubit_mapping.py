"""Tests for the MUX-level CheckResonatorQubitMapping task."""

import json
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import pytest
from typing_extensions import override

import qdash_qubex.tasks as qubex_tasks
from qdash.api.lib.task_catalog import load_bundled_task_catalog
from qdash.common.config.plugins import get_tasks
from qdash.common.mux_mapping import MuxMapping
from qdash.workflow.calibtasks.instances import is_mux_task
from qdash.workflow.service._internal.execution.one_qubit_stage_runner import batch_capable_tasks
from qdash_qubex.analysis.spectroscopy import QubitFrequencyWindowResult, ResonatorCandidate
from qdash_qubex.tasks._multiplexed.sweep import MultiplexedReadout
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.cw import check_resonator_qubit_mapping
from qdash_qubex.tasks.cw._mapping import measurement as mapping_measurement
from qdash_qubex.tasks.cw._mapping import results as mapping_results
from qdash_qubex.tasks.cw._mapping import windows as mapping_windows
from qdash_qubex.tasks.cw._mapping.candidates import assign_readout_groups, read_stored_readouts
from qdash_qubex.tasks.cw._mapping.measurement import has_crosstalk_ambiguity
from qdash_qubex.tasks.cw._mapping.settings import retry_powers
from qdash_qubex.tasks.cw._mapping.traces import extract_phase_traces
from qdash_qubex.tasks.cw.check_resonator_qubit_mapping import (
    CheckResonatorQubitMapping,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

FREQUENCY_RANGE = (3.0, 5.75, 0.02)
# Provisional readout settings written by CheckResonatorSpectroscopy, in qid order.
StoredReadout = tuple[float, float, float | None]
STORED: dict[str, StoredReadout] = {
    "0": (10.10, 0.10, -20.0),
    "1": (10.20, 0.11, -19.0),
    "2": (10.30, 0.12, -18.0),
    "3": (10.40, 0.13, -17.0),
}
# True owner of each stored resonator: the stored order is wrong for Q00 and Q01.
TRUE_RESONATOR = {"Q00": 10.20, "Q01": 10.10, "Q02": 10.30, "Q03": 10.40}
F01 = {"Q00": 4.0, "Q01": 4.3, "Q02": 4.6, "Q03": 5.0}
WINDOW_KEYS = {"qubit_frequency_window_min", "qubit_frequency_window_max"}


class FakeExperiment:
    """Qubit spectroscopy that responds only when reading out the qubit's resonator."""

    def __init__(
        self,
        responses: dict[tuple[str, float], float] | None = None,
        qubit_labels: list[str] | None = None,
    ) -> None:
        if responses is None:
            responses = dict.fromkeys(TRUE_RESONATOR.items(), 0.5)
        self.responses = responses
        self.qubit_labels = qubit_labels or ["Q00", "Q01", "Q02", "Q03"]
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.calib_note = MagicMock()
        self._rng = np.random.default_rng(7)

    def get_qubit_label(self, index: int) -> str:
        return f"Q{index:02d}"

    def modified_frequencies(self, _overrides: dict[str, float]) -> Any:
        return nullcontext()

    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((target, kwargs))
        frequencies = np.asarray(kwargs["frequency_range"], dtype=float)
        phases = self._rng.normal(0.0, 0.02, frequencies.size)
        height = self.responses.get((target, round(kwargs["readout_frequency"], 6)), 0.0)
        phases += height / (1.0 + ((frequencies - F01[target]) / 0.05) ** 2)
        powers = np.asarray(kwargs["power_range"], dtype=float)
        return {
            "frequency_range": frequencies,
            "power_range": powers,
            "data": np.tile(phases, (powers.size, 1)),
        }


def _stored_entry(frequency: float, amplitude: float, power: float | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "readout_frequency": {"value": frequency, "unit": "GHz"},
        "resonator_frequency": {"value": frequency, "unit": "GHz"},
        "readout_amplitude": {"value": amplitude},
    }
    if power is not None:
        entry["optimal_power"] = {"value": power}
    return entry


def _make_task(
    monkeypatch: pytest.MonkeyPatch,
    exp: FakeExperiment,
    stored: dict[str, StoredReadout] | None = None,
) -> tuple[CheckResonatorQubitMapping, QubexBackend]:
    entries: dict[str, StoredReadout] = STORED if stored is None else stored
    task = CheckResonatorQubitMapping()
    task.run_parameters["frequency_range"].value = FREQUENCY_RANGE
    rep = entries.get("0")
    if rep is not None:
        task.input_parameters["readout_frequency"].value = rep[0]
        task.input_parameters["readout_amplitude"].value = rep[1]
    backend = cast(
        "QubexBackend",
        SimpleNamespace(config={}, ensure_mux_mapping_compatible=MuxMapping.legacy),
    )
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(
        task,
        "_stored_calibration",
        lambda _backend, qid: _stored_entry(*entries[qid]) if qid in entries else {},
    )
    return task, backend


def _empty_backend() -> QubexBackend:
    """A backend without a bound calibration provider: it holds no stored calibration."""
    return cast(
        "QubexBackend",
        SimpleNamespace(
            config={},
            ensure_mux_mapping_compatible=MuxMapping.legacy,
            get_qubit_calibration_data=lambda _qid: {},
        ),
    )


def test_measures_every_pair_one_at_a_time_at_default_powers(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)

    run_result = task.run(backend, "0")

    assert len(exp.calls) == 16
    pairs = {(target, kwargs["readout_frequency"]) for target, kwargs in exp.calls}
    assert len(pairs) == 16
    for target, kwargs in exp.calls:
        assert isinstance(target, str)  # one qubit per call: no multiplexing
        np.testing.assert_array_equal(kwargs["power_range"], [-15.0, 0.0])
        assert np.diff(kwargs["frequency_range"]) == pytest.approx(0.02)
        assert kwargs["plot"] is False
        assert kwargs["save_image"] is False
        assert kwargs["n_shots"] == 512
        assert kwargs["shot_interval"] == 1024.0
        assert kwargs["simultaneous_drive"] is True
        stored = {values[0]: values[1] for values in STORED.values()}
        assert kwargs["readout_amplitude"] == stored[kwargs["readout_frequency"]]
    # The calibration note is saved in postprocess, after the raw data.
    exp.calib_note.save.assert_not_called()
    np.testing.assert_array_equal(run_result.raw_result["power_range"], [-15.0, 0.0])


def test_postprocess_publishes_swapped_readout_parameters(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    published = {}
    for qid in ("0", "1", "2", "3"):
        result = task.postprocess(backend, qid, run_result)
        assert result.validation_error is None
        assert len(result.figures) == 1
        published[qid] = {name: param.value for name, param in result.output_parameters.items()}

    readout_keys = ("resonator_frequency", "readout_amplitude", "optimal_power")
    assert {key: published["0"][key] for key in readout_keys} == {
        "resonator_frequency": 10.20,
        "readout_amplitude": 0.11,
        "optimal_power": -19.0,
    }
    assert {key: published["1"][key] for key in readout_keys} == {
        "resonator_frequency": 10.10,
        "readout_amplitude": 0.10,
        "optimal_power": -20.0,
    }
    assert published["2"]["resonator_frequency"] == 10.30
    assert published["3"]["resonator_frequency"] == 10.40
    assert task.output_spec["resonator_frequency"].publish_targets == (
        "resonator_frequency",
        "readout_frequency",
    )


UNVERIFIED_RESPONSES = {
    ("Q00", 10.20): 0.5,
    ("Q01", 10.10): 0.5,
    # Q02 responds equally at two candidates; Q03 never responds.
    ("Q02", 10.30): 0.5,
    ("Q02", 10.40): 0.5,
}


def test_unverified_qubits_get_validation_error_and_no_outputs(monkeypatch) -> None:
    exp = FakeExperiment(UNVERIFIED_RESPONSES)
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["continue_on_ambiguous"].value = False
    run_result = task.run(backend, "0")

    ambiguous = task.postprocess(backend, "2", run_result)
    silent = task.postprocess(backend, "3", run_result)
    mapped = task.postprocess(backend, "0", run_result)

    assert ambiguous.output_parameters == {}
    assert ambiguous.validation_error is not None
    assert "ambiguous" in ambiguous.validation_error
    assert len(ambiguous.figures) == 1
    assert silent.output_parameters == {}
    assert silent.validation_error is not None
    assert "no_response" in silent.validation_error
    assert mapped.validation_error is None
    assert mapped.output_parameters["resonator_frequency"].value == 10.20


def test_candidate_without_optimal_power_publishes_frequency_and_amplitude(monkeypatch) -> None:
    stored = dict(STORED)
    stored["1"] = (10.20, 0.11, None)
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp, stored)

    result = task.postprocess(backend, "0", task.run(backend, "0"))

    assert (
        set(result.output_parameters) == {"resonator_frequency", "readout_amplitude"} | WINDOW_KEYS
    )


def test_complex_trace_is_converted_to_phase() -> None:
    phases = np.array([0.1, -0.4, 1.2, 3.0])
    result = {"frequency_range": [4.0, 4.02, 4.04, 4.06], "data": [np.exp(1j * phases)]}

    frequencies, rows = extract_phase_traces(result, 1)
    extracted = rows[0]

    np.testing.assert_allclose(frequencies, [4.0, 4.02, 4.04, 4.06])
    np.testing.assert_allclose(extracted, phases)
    assert extracted.dtype == np.float64


def test_real_trace_and_phases_key_are_read_directly() -> None:
    result = {"frequency_range": [4.0, 4.02], "phases": [0.5, -0.5]}

    _frequencies, extracted = extract_phase_traces(result, 1)

    np.testing.assert_allclose(extracted, [[0.5, -0.5]])


def test_does_not_publish_qubit_frequency_outputs() -> None:
    assert {"coarse_qubit_frequency", "f01", "qubit_frequency"}.isdisjoint(
        CheckResonatorQubitMapping.output_spec
    )
    publish_targets = {
        target
        for spec in CheckResonatorQubitMapping.output_spec.values()
        for target in spec.publish_targets
    }
    assert "control_frequency" not in publish_targets


def test_representative_uses_resolved_inputs(monkeypatch) -> None:
    exp = FakeExperiment({("Q00", 10.15): 0.5, ("Q01", 10.20): 0.5})
    task, backend = _make_task(monkeypatch, exp)
    task.input_parameters["readout_frequency"].value = 10.15  # explicit override

    task.run(backend, "0")

    assert 10.15 in {kwargs["readout_frequency"] for _target, kwargs in exp.calls}
    assert 10.10 not in {kwargs["readout_frequency"] for _target, kwargs in exp.calls}


def test_duplicate_and_missing_candidates_are_dropped(monkeypatch) -> None:
    stored: dict[str, StoredReadout] = {
        "0": (10.10, 0.10, -20.0),
        "1": (10.1002, 0.11, -19.0),  # same resonator stored twice
        "2": (10.30, 0.12, -18.0),
    }
    exp = FakeExperiment({("Q00", 10.10): 0.5, ("Q02", 10.30): 0.5})
    task, backend = _make_task(monkeypatch, exp, stored)

    run_result = task.run(backend, "0")

    mapping = run_result.raw_result["mapping"]
    assert [c.frequency for c in mapping.candidates] == [10.10, 10.30]
    assert [c.source_qid for c in mapping.candidates] == ["0", "2"]
    assert len(exp.calls) == 8


def test_fewer_than_two_candidates_fails_before_measuring(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp, {"0": (10.10, 0.10, -20.0)})

    with pytest.raises(ValueError, match="at least 2 resonator candidates"):
        task.run(backend, "0")
    assert exp.calls == []


def test_unloaded_qubit_is_not_measured_and_fails_postprocess(monkeypatch) -> None:
    exp = FakeExperiment(qubit_labels=["Q00", "Q01", "Q02"])
    task, backend = _make_task(monkeypatch, exp)

    run_result = task.run(backend, "0")
    result = task.postprocess(backend, "3", run_result)

    assert len(exp.calls) == 12
    assert result.output_parameters == {}
    assert result.validation_error == "Resonator mapping did not measure qid=3"


@pytest.mark.parametrize(
    ("name", "value", "match"),
    [
        ("drive_power", 3.0, "drive_power must be finite and at most 0 dB"),
        ("power_range", (-10, 15, 10), "power_range must be finite and at most 0 dB"),
        ("power_range", (0, -10, 5), r"'power_range' sweep np\.arange\(0, -10, 5\) has no points"),
        ("window_width", 0.0, "window_width must be finite and positive"),
    ],
)
def test_invalid_power_or_window_settings_fail_before_measuring(
    monkeypatch, name: str, value: Any, match: str
) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters[name].value = value

    with pytest.raises(ValueError, match=match):
        task.run(backend, "0")
    assert exp.calls == []


def test_explicit_drive_power_measures_that_single_power(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["drive_power"].value = -3.0

    run_result = task.run(backend, "0")

    assert len(exp.calls) == 16
    for _target, kwargs in exp.calls:
        np.testing.assert_array_equal(kwargs["power_range"], [-3.0])
    assert run_result.raw_result["mapping"].mapped_qids == ("0", "1", "2", "3")
    assert task.postprocess(backend, "0", run_result).validation_error is None


def test_power_range_is_measured_in_ascending_order(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["power_range"].value = (0, -30, -10)

    task.run(backend, "0")

    np.testing.assert_array_equal(exp.calls[0][1]["power_range"], [-20.0, -10.0, 0.0])


def test_snapshot_without_new_parameters_replays_single_drive_power(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    del task.run_parameters["power_range"]
    del task.run_parameters["window_width"]
    task.run_parameters["drive_power"].value = 0.0

    run_result = task.run(backend, "0")

    np.testing.assert_array_equal(exp.calls[0][1]["power_range"], [0.0])
    assert set(run_result.raw_result["windows"]) == {"0", "1", "2", "3"}


def _published_window(outputs: dict[str, Any]) -> tuple[float, float]:
    window_min = outputs["qubit_frequency_window_min"].value
    window_max = outputs["qubit_frequency_window_max"].value
    assert isinstance(window_min, float)
    assert isinstance(window_max, float)
    return window_min, window_max


def test_mapped_qubits_publish_frequency_window_around_their_response(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    for qid, label in zip(("0", "1", "2", "3"), F01, strict=True):
        outputs = task.postprocess(backend, qid, run_result).output_parameters
        window_min, window_max = _published_window(outputs)
        assert window_min < F01[label] < window_max
        assert window_max - window_min == pytest.approx(1.2, abs=0.03)
    shaded = [
        shape
        for shape in run_result.raw_result["fig"].layout.shapes
        if shape.fillcolor == "rgba(12, 93, 165, 0.12)"
    ]
    assert len(shaded) == 4


def test_default_run_figure_overlays_both_powers(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    figure = task.postprocess(backend, "0", run_result).figures[0]

    cells = [trace for trace in figure.data if not trace.showlegend]
    assert len(cells) == 32
    assert sum(trace.name.endswith("(0 dB)") and trace.fill == "tozeroy" for trace in cells) == 16
    assert (
        sum(trace.name.endswith("(-15 dB)") and trace.line.dash == "dash" for trace in cells) == 16
    )
    assert [trace.name for trace in figure.data if trace.showlegend] == ["0 dB", "-15 dB"]
    raw_traces = run_result.raw_result["traces_by_power"]
    assert len(raw_traces) == 2
    assert all(len(grid) == 4 and all(len(row) == 4 for row in grid) for grid in raw_traces)


def test_single_drive_power_figure_has_no_power_legend(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["drive_power"].value = 0.0

    figure = task.postprocess(backend, "0", task.run(backend, "0")).figures[0]

    assert len(figure.data) == 16
    assert not any(trace.showlegend for trace in figure.data)


def test_window_width_sets_published_window_width(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["window_width"].value = 0.6

    outputs = task.postprocess(backend, "2", task.run(backend, "0")).output_parameters

    window_min, window_max = _published_window(outputs)
    assert window_max - window_min == pytest.approx(0.6, abs=0.03)


class TelegraphLowPowerExperiment(FakeExperiment):
    """Candidate C0 (10.10 GHz) telegraphs at -15 dB; at 0 dB Q01 responds there at 5.2 GHz."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if kwargs["readout_frequency"] != 10.10:
            return result
        frequencies = result["frequency_range"]
        rows = []
        for power in result["power_range"]:
            phases = self._rng.normal(0.0, 0.02, frequencies.size)
            if power < 0.0:
                high = np.resize([True, False, True, False, False], frequencies.size)
                phases += np.where(high, self._rng.uniform(2.0, 3.0, frequencies.size), 0.0)
            elif target == "Q01":
                phases += 0.5 / (1.0 + ((frequencies - 5.2) / 0.05) ** 2)
            rows.append(phases)
        return {**result, "data": np.vstack(rows)}


def test_window_skips_powers_where_mapped_column_is_telegraph_noise(monkeypatch) -> None:
    exp = TelegraphLowPowerExperiment()
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    mapping = run_result.raw_result["mapping"]
    assert mapping.outcomes["1"].status == "mapped"
    assert mapping.candidates[mapping.outcomes["1"].candidate_position].frequency == 10.10
    window = run_result.raw_result["windows"]["1"]
    assert window.selected_power == 0.0
    assert set(window.row_scores) == {0.0}
    outputs = task.postprocess(backend, "1", run_result).output_parameters
    window_min, window_max = _published_window(outputs)
    assert window_min < 5.2 < window_max


def test_window_is_omitted_when_mapped_column_is_telegraph_at_every_power(monkeypatch) -> None:
    exp = TelegraphLowPowerExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["drive_power"].value = 0.0
    monkeypatch.setattr(
        mapping_windows,
        "detect_telegraph_columns",
        lambda _frequencies, grid: [True] * len(grid[0]),
    )
    run_result = task.run(backend, "0")

    assert run_result.raw_result["windows"] == {}
    result = task.postprocess(backend, "1", run_result)
    assert result.validation_error is None
    assert WINDOW_KEYS.isdisjoint(result.output_parameters)


def test_failed_window_omits_window_outputs_but_publishes_mapping(monkeypatch) -> None:
    failed = QubitFrequencyWindowResult(
        window_min=None,
        window_max=None,
        center_frequency=None,
        selected_power=None,
        selected_score=0.0,
        row_scores={},
        reason="no significant response",
    )
    monkeypatch.setattr(
        mapping_windows,
        "estimate_qubit_frequency_window",
        lambda *_args, **_kwargs: failed,
    )
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    result = task.postprocess(backend, "0", run_result)

    assert run_result.raw_result["windows"] == {}
    assert result.validation_error is None
    assert set(result.output_parameters) == {
        "resonator_frequency",
        "readout_amplitude",
        "optimal_power",
    }


class CrosstalkHighPowerExperiment(FakeExperiment):
    """At 0 dB every qubit drives a broad response into every readout resonator."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        frequencies = result["frequency_range"]
        own = TRUE_RESONATOR[target] == round(kwargs["readout_frequency"], 6)
        rows = []
        for power in result["power_range"]:
            phases = self._rng.normal(0.0, 0.02, frequencies.size)
            height = (2.0 if own else 1.8) if power >= 0.0 else (0.5 if own else 0.0)
            phases += height / (1.0 + ((frequencies - F01[target]) / 0.15) ** 2)
            rows.append(phases)
        return {**result, "data": np.vstack(rows)}


def test_low_power_mapping_replaces_mean_saturated_by_high_power_crosstalk(
    monkeypatch, caplog
) -> None:
    exp = CrosstalkHighPowerExperiment()
    task, backend = _make_task(monkeypatch, exp)
    monkeypatch.setattr(check_resonator_qubit_mapping, "run_logger", lambda fallback: fallback)

    with caplog.at_level("INFO", logger=check_resonator_qubit_mapping.logger.name):
        run_result = task.run(backend, "0")

    mapping = run_result.raw_result["mapping"]
    assert mapping.mapped_qids == ("0", "1", "2", "3")
    assert "using the -15 dB mapping (4 mapped)" in caplog.text
    published = task.postprocess(backend, "0", run_result).output_parameters
    assert published["resonator_frequency"].value == 10.20


class CrosstalkAmbiguousExperiment(FakeExperiment):
    """Q01 and Q02 drive crosstalk into each other's resonator at -15 dB and above."""

    crosstalk_floor_db = -15.0

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        frequencies = result["frequency_range"]
        readout = round(kwargs["readout_frequency"], 6)
        crosstalk = (target, readout) in {("Q01", 10.30), ("Q02", 10.10)}
        rows = []
        for power in result["power_range"]:
            phases = self._rng.normal(0.0, 0.02, frequencies.size)
            if TRUE_RESONATOR[target] == readout:
                phases += 0.5 / (1.0 + ((frequencies - F01[target]) / 0.05) ** 2)
            elif crosstalk and power >= self.crosstalk_floor_db:
                phases += 0.4 / (1.0 + ((frequencies - F01[target]) / 0.05) ** 2)
            rows.append(phases)
        return {**result, "data": np.vstack(rows)}


def _measured_powers(exp: FakeExperiment) -> list[list[float]]:
    """The distinct power_range of each measurement pass, in call order."""
    passes: list[list[float]] = []
    for _target, kwargs in exp.calls:
        powers = np.asarray(kwargs["power_range"], dtype=float).tolist()
        if not passes or passes[-1] != powers:
            passes.append(powers)
    return passes


def test_clean_mapping_does_not_retry_at_lower_power(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)

    task.run(backend, "0")

    assert len(exp.calls) == 16
    assert _measured_powers(exp) == [[-15.0, 0.0]]


def test_crosstalk_ambiguity_retries_at_lower_power_until_resolved(monkeypatch) -> None:
    exp = CrosstalkAmbiguousExperiment()
    task, backend = _make_task(monkeypatch, exp)
    figure_powers: list[list[float]] = []
    create_figure = mapping_results.create_mapping_grid_figure

    def recording_figure(*args: Any, **kwargs: Any) -> Any:
        figure_powers.append(kwargs["powers"])
        return create_figure(*args, **kwargs)

    monkeypatch.setattr(mapping_results, "create_mapping_grid_figure", recording_figure)

    run_result = task.run(backend, "0")

    assert _measured_powers(exp) == [[-15.0, 0.0], [-25.0]]  # stops before -35 dB
    # The ambiguous C0 and C2 columns are first retried at a lower readout power, at the
    # initial drive powers only; crosstalk does not depend on it, so the retry is discarded
    # and the lower drive power reads out with the stored amplitudes.
    readout_retry = exp.calls[16:24]
    assert {kwargs["readout_frequency"] for _target, kwargs in readout_retry} == {10.10, 10.30}
    assert all(kwargs["readout_amplitude"] < 0.10 for _target, kwargs in readout_retry)
    stored = {values[0]: values[1] for values in STORED.values()}
    for _target, kwargs in exp.calls[24:]:
        assert kwargs["readout_amplitude"] == stored[kwargs["readout_frequency"]]
    assert len(exp.calls) == 40
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-25.0, -15.0, 0.0])
    task.postprocess(backend, "0", run_result)
    assert figure_powers == [[-25.0, -15.0, 0.0]]
    assert len(raw["traces_by_power"]) == 3
    assert "Q01@C0@-25dB" in raw["spectroscopy"]
    # The highest-power grid stays last: Q02 shows crosstalk on C0 only above -25 dB.
    q02_on_c0 = [np.max(grid[2][0]) for grid in raw["traces_by_power"]]
    assert q02_on_c0[0] < 0.2 < q02_on_c0[-1]


def test_missing_dip_ambiguity_does_not_retry_at_lower_power(monkeypatch) -> None:
    # Q00 responds only on C0, which the much stronger Q01 claims.
    exp = FakeExperiment(
        {("Q00", 10.10): 0.3, ("Q01", 10.10): 2.0, ("Q02", 10.30): 0.5, ("Q03", 10.40): 0.5}
    )
    task, backend = _make_task(monkeypatch, exp)

    outcome = task.run(backend, "0").raw_result["mapping"].outcomes["0"]

    assert (outcome.status, outcome.candidate_position) == ("ambiguous", None)
    assert _measured_powers(exp) == [[-15.0, 0.0]]


def test_explicit_drive_power_does_not_retry_at_lower_power(monkeypatch) -> None:
    exp = CrosstalkAmbiguousExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["drive_power"].value = -15.0

    mapping = task.run(backend, "0").raw_result["mapping"]

    assert mapping.outcomes["1"].status == "ambiguous"
    assert _measured_powers(exp) == [[-15.0]]


def test_empty_retry_offsets_disable_lower_power_retry(monkeypatch) -> None:
    exp = CrosstalkAmbiguousExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["retry_lower_power_offsets_db"].value = []

    mapping = task.run(backend, "0").raw_result["mapping"]

    assert mapping.outcomes["1"].status == "ambiguous"
    assert _measured_powers(exp) == [[-15.0, 0.0]]


def test_retry_powers_are_floored_and_skip_measured_powers(monkeypatch) -> None:
    task, _backend = _make_task(monkeypatch, FakeExperiment())
    task.run_parameters["retry_lower_power_offsets_db"].value = [-15.0, -10.0, -50.0, -60.0]

    offsets = task._run_float_list("retry_lower_power_offsets_db")
    assert retry_powers(offsets, np.array([-15.0, 0.0])) == [-30.0, -25.0, -60.0]


@pytest.mark.parametrize("offset", [0.0, 5.0, float("nan"), float("-inf")])
def test_non_negative_or_non_finite_retry_offset_fails_before_measuring(
    monkeypatch, offset: float
) -> None:
    # The run parameter rejects a non-finite item itself; the task rejects a non-negative one.
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["retry_lower_power_offsets_db"].value = [-10.0, offset]

    with pytest.raises(ValueError, match=r"retry_lower_power_offsets_db('? item)? must be finite"):
        task.run(backend, "0")
    assert exp.calls == []


def test_close_distinct_retry_powers_keep_separate_spectroscopy_keys(monkeypatch) -> None:
    exp = CrosstalkAmbiguousExperiment()
    exp.crosstalk_floor_db = -np.inf  # stays ambiguous, so every retry power is measured
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["retry_lower_power_offsets_db"].value = [-10.00001, -10.00002]

    spectroscopy = task.run(backend, "0").raw_result["spectroscopy"]

    assert {"Q01@C0@-25.00001dB", "Q01@C0@-25.00002dB"} <= set(spectroscopy)
    assert len(spectroscopy) == 48


def test_snapshot_without_retry_offsets_uses_default_retry(monkeypatch) -> None:
    exp = CrosstalkAmbiguousExperiment()
    task, backend = _make_task(monkeypatch, exp)
    del task.run_parameters["retry_lower_power_offsets_db"]

    task.run(backend, "0")

    assert _measured_powers(exp) == [[-15.0, 0.0], [-25.0]]


def test_extract_traces_reads_every_power_row() -> None:
    rows = np.array([[0.1, 0.2, 0.3], [1.1, 1.2, 1.3]])
    result = {"frequency_range": [4.0, 4.02, 4.04], "data": np.exp(1j * rows)}

    frequencies, phases = extract_phase_traces(result, 2)

    np.testing.assert_allclose(frequencies, [4.0, 4.02, 4.04])
    np.testing.assert_allclose(phases, rows)


def test_extract_traces_reads_1d_phases_as_one_power() -> None:
    result = {"frequency_range": [4.0, 4.02], "phases": [0.5, -0.5]}

    _frequencies, phases = extract_phase_traces(result, 1)

    np.testing.assert_allclose(phases, [[0.5, -0.5]])


def test_extract_traces_rejects_unexpected_power_count() -> None:
    result = {"frequency_range": [4.0, 4.02], "data": [[0.5, -0.5]]}

    with pytest.raises(ValueError, match=r"expected \(2, 2\)"):
        extract_phase_traces(result, 2)


def test_frequency_range_is_resolved_from_control_box_with_coarse_step(monkeypatch) -> None:
    task = CheckResonatorQubitMapping()
    exp = MagicMock()
    exp.readout_duration = 1024.0
    exp.ctx.experiment_system.get_control_box_for_qubit.return_value = SimpleNamespace(
        traits=SimpleNamespace(default_control_frequency_range=(3.0, 5.75, 0.005))
    )
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    task.resolve_run_parameters(_empty_backend(), "0")

    assert task.run_parameters["frequency_range"].value == (3.0, 5.75, 0.02)
    exp.ctx.experiment_system.get_control_box_for_qubit.assert_called_once_with("Q00")


def test_snapshot_without_frequency_step_resolves_with_the_declared_default(monkeypatch) -> None:
    task = CheckResonatorQubitMapping()
    del task.run_parameters["frequency_step"]
    exp = MagicMock()
    exp.readout_duration = 1024.0
    exp.ctx.experiment_system.get_control_box_for_qubit.return_value = SimpleNamespace(
        traits=SimpleNamespace(default_control_frequency_range=(3.0, 5.75, 0.005))
    )
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    task.resolve_run_parameters(_empty_backend(), "0")

    default = CheckResonatorQubitMapping.run_spec["frequency_step"].default
    assert task.run_parameters["frequency_range"].value == (3.0, 5.75, default)


def test_explicit_frequency_range_is_kept(monkeypatch) -> None:
    task = CheckResonatorQubitMapping()
    task.run_parameters["frequency_range"].value = (4.0, 5.0, 0.01)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: MagicMock())

    task.resolve_run_parameters(_empty_backend(), "0")

    assert task.run_parameters["frequency_range"].value == (4.0, 5.0, 0.01)


def test_mux_members_come_from_pinned_mapping(monkeypatch) -> None:
    exp = FakeExperiment(qubit_labels=["Q04", "Q05", "Q06", "Q07"])
    task, _backend = _make_task(monkeypatch, exp)
    mapping = MuxMapping.from_groups({1: ["4", "5", "6", "7"]})
    backend = cast("QubexBackend", SimpleNamespace(ensure_mux_mapping_compatible=lambda: mapping))

    assert task._mux_qids(backend, "6") == ["4", "5", "6", "7"]


def test_task_is_registered_in_catalog_and_backend() -> None:
    assert CheckResonatorQubitMapping.is_mux_level is True
    assert CheckResonatorQubitMapping.task_type == "qubit"
    assert "CheckResonatorQubitMapping" in qubex_tasks.__all__
    assert is_mux_task("CheckResonatorQubitMapping", "qubex")
    assert "CheckResonatorQubitMapping" in get_tasks("qubex")

    catalog = load_bundled_task_catalog()
    assert "CheckResonatorQubitMapping" in {task["name"] for task in catalog["backends"]["qubex"]}


# ------------------------------------------------------------------ review fixes


def test_task_is_batch_capable() -> None:
    assert CheckResonatorQubitMapping.supports_batch_run()
    assert not QubexTask.supports_batch_run()
    assert batch_capable_tasks("qubex")["CheckResonatorQubitMapping"] is True


def test_representative_without_stored_readout_uses_other_candidates(monkeypatch) -> None:
    stored: dict[str, StoredReadout] = {
        "1": (10.20, 0.11, -19.0),
        "2": (10.30, 0.12, -18.0),
    }
    exp = FakeExperiment({("Q01", 10.20): 0.5, ("Q02", 10.30): 0.5})
    task, backend = _make_task(monkeypatch, exp, stored)
    for name in ("readout_frequency", "readout_amplitude"):
        spec = CheckResonatorQubitMapping.input_spec[name]
        assert spec.resolution == "database_optional"
        spec.validate_effective_value(name, None)  # the task runner accepts no value
        assert task.input_parameters[name].value is None

    run_result = task.run(backend, "0")

    mapping = run_result.raw_result["mapping"]
    assert [c.frequency for c in mapping.candidates] == [10.20, 10.30]
    assert task.postprocess(backend, "1", run_result).validation_error is None
    assert task.postprocess(backend, "0", run_result).output_parameters == {}


def test_resolved_candidates_are_recorded_for_replay(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)

    task.resolve_run_parameters(backend, "0")

    recorded = json.loads(str(task.run_parameters["resonator_candidates"].value))
    assert recorded == [
        {
            "qid": qid,
            "readout_frequency": frequency,
            "readout_amplitude": amplitude,
            "optimal_power": power,
        }
        for qid, (frequency, amplitude, power) in STORED.items()
    ]


def test_replay_uses_recorded_candidates_instead_of_live_calibration(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["resonator_candidates"].value = json.dumps(
        [
            {"qid": qid, "readout_frequency": f, "readout_amplitude": a, "optimal_power": p}
            for qid, (f, a, p) in STORED.items()
        ]
    )
    # The live calibration has changed since the recorded run.
    monkeypatch.setattr(
        task,
        "_stored_calibration",
        lambda _backend, qid: _stored_entry(11.0 + int(qid), 0.5, -1.0),
    )

    task.resolve_run_parameters(backend, "0")
    task.run(backend, "0")

    measured = {kwargs["readout_frequency"] for _target, kwargs in exp.calls}
    assert measured == {10.10, 10.20, 10.30, 10.40}


@pytest.mark.parametrize(
    ("value", "match"),
    [
        ("not json", "not valid JSON"),
        ('{"qid": "0"}', "JSON array"),
        ('[{"qid": "0", "readout_frequency": "10.1"}]', "must be a number"),
        ('[{"qid": "0"}, {"qid": "0"}]', "more than once"),
        ('[{"qid": "9", "readout_frequency": 10.1, "readout_amplitude": 0.1}]', "outside MUX"),
    ],
)
def test_malformed_recorded_candidates_are_rejected(monkeypatch, value: str, match: str) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["resonator_candidates"].value = value

    with pytest.raises(ValueError, match=match):
        task.run(backend, "0")
    assert exp.calls == []


def test_recorded_candidates_with_fewer_than_two_entries_fail(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.input_parameters["readout_frequency"].value = None
    task.input_parameters["readout_amplitude"].value = None
    task.run_parameters[
        "resonator_candidates"
    ].value = '[{"qid": "1", "readout_frequency": 10.2, "readout_amplitude": 0.1}]'

    with pytest.raises(ValueError, match="at least 2 resonator candidates"):
        task.run(backend, "0")


def test_representative_frequency_override_drops_stale_optimal_power(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.input_parameters["readout_frequency"].value = 10.15

    mapping = task.run(backend, "0").raw_result["mapping"]

    overridden = next(c for c in mapping.candidates if c.source_qid == "0")
    assert overridden.frequency == 10.15
    assert overridden.optimal_power is None
    untouched = next(c for c in mapping.candidates if c.source_qid == "1")
    assert untouched.optimal_power == -19.0


def test_unchanged_representative_input_keeps_optimal_power(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)

    mapping = task.run(backend, "0").raw_result["mapping"]

    assert next(c for c in mapping.candidates if c.source_qid == "0").optimal_power == -20.0


def test_strong_mapping_publishes_over_a_silent_measured_holder(monkeypatch) -> None:
    # Q00 maps to C1, which qid 1 stores; qid 1 was measured silent on C1.
    exp = FakeExperiment({("Q00", 10.20): 0.5, ("Q02", 10.30): 0.5, ("Q03", 10.40): 0.5})
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    assert run_result.raw_result["mapping"].outcomes["1"].status == "no_response"
    assert run_result.raw_result["withheld"] == {}
    published = task.postprocess(backend, "0", run_result)
    assert published.validation_error is None
    assert published.output_parameters["resonator_frequency"].value == pytest.approx(10.20)


def test_mapping_onto_a_resonator_kept_by_a_failed_qubit_is_withheld(monkeypatch) -> None:
    # Q00 maps to C1, which qid 1 stores; qid 1 has no response and keeps C1.
    monkeypatch.setattr(check_resonator_qubit_mapping, "WITHHELD_OVERRIDE_RATIO", None)
    exp = FakeExperiment({("Q00", 10.20): 0.5, ("Q02", 10.30): 0.5, ("Q03", 10.40): 0.5})
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    assert run_result.raw_result["mapping"].outcomes["0"].status == "mapped"
    withheld = task.postprocess(backend, "0", run_result)
    failed = task.postprocess(backend, "1", run_result)

    assert withheld.output_parameters == {}
    assert set(run_result.raw_result["windows"]) == {"2", "3"}
    assert withheld.validation_error is not None
    assert "withheld" in withheld.validation_error
    assert "qid=1" in withheld.validation_error
    assert failed.output_parameters == {}
    for qid in ("2", "3"):
        assert task.postprocess(backend, qid, run_result).validation_error is None
    badges = [a.text for a in run_result.raw_result["fig"].layout.annotations]
    assert badges.count("WITHHELD") == 1


def test_complete_swap_publishes_both_qubits(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    assert run_result.raw_result["withheld"] == {}
    zero = task.postprocess(backend, "0", run_result)
    one = task.postprocess(backend, "1", run_result)
    assert zero.output_parameters["resonator_frequency"].value == 10.20
    assert one.output_parameters["resonator_frequency"].value == 10.10


def test_recorded_candidates_are_accepted_as_task_call_settings() -> None:
    from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec, step_calls
    from qdash.plugin_sdk import BaseTask
    from qdash.workflow.calibtasks.instances import generate_task_instances
    from qdash.workflow.engine.task_parameters import (
        normalize_task_settings,
        validate_task_settings,
    )

    value = json.dumps(
        [{"qid": "1", "readout_frequency": 10.2, "readout_amplitude": 0.1, "optimal_power": None}]
    )
    spec = CalibrationPipelineSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"mux_ids": [0]},
            "steps": [
                {
                    "type": "OneQubit",
                    "tasks": [
                        {
                            "name": "CheckResonatorQubitMapping",
                            "run": {"resonator_candidates": value},
                        }
                    ],
                }
            ],
        }
    )
    call = step_calls(spec.steps[0])[0]
    normalized = normalize_task_settings(call.name, {"run": call.run or {}, "input": {}})
    registry = BaseTask.registry["qubex"]
    validate_task_settings(registry[call.name], call.name, normalized, source="test")
    task = generate_task_instances([call.name], {call.name: normalized}, "qubex")[call.name]

    assert task.run_parameters["resonator_candidates"].value == value


def _install_fake_multiplexing(
    monkeypatch: pytest.MonkeyPatch, task: CheckResonatorQubitMapping
) -> list[dict[str, Any]]:
    """Route multiplexed measurements through the experiment's per-pair response model.

    Readouts are measured in group order, so the fake draws the same noise as the
    pair-at-a-time path and both paths see identical traces. ``_measure_pair``
    fails, so the multiplexed path cannot fall back to it.
    """
    calls: list[dict[str, Any]] = []

    def fake_multiplexed(
        exp: FakeExperiment,
        qubit_label: str,
        readouts: list[MultiplexedReadout],
        **kwargs: Any,
    ) -> dict[str, dict[str, Any]]:
        calls.append({"qubit": qubit_label, "readouts": list(readouts), **kwargs})
        return {
            readout.resonator_label: exp.qubit_spectroscopy(
                qubit_label,
                frequency_range=kwargs["frequency_range"],
                power_range=kwargs["power_range"],
                readout_frequency=readout.frequency,
                readout_amplitude=readout.readout_amplitude,
            )
            for readout in readouts
        }

    def no_pair(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("multiplex_readout must not measure one pair at a time")

    monkeypatch.setattr(mapping_measurement, "multiplexed_qubit_spectroscopy", fake_multiplexed)
    monkeypatch.setattr(task, "_measure_pair", no_pair)
    return calls


def _group_layout(calls: list[dict[str, Any]], qubit: str) -> list[list[tuple[str, float]]]:
    return [
        [(readout.resonator_label, readout.frequency) for readout in call["readouts"]]
        for call in calls
        if call["qubit"] == qubit
    ]


def test_multiplex_readout_defaults_off_and_measures_pairs(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    monkeypatch.setattr(
        mapping_measurement,
        "multiplexed_qubit_spectroscopy",
        lambda *_args, **_kwargs: pytest.fail("multiplexed path used by default"),
    )
    measure_pair = MagicMock(wraps=task._measure_pair)
    monkeypatch.setattr(task, "_measure_pair", measure_pair)

    task.run(backend, "0")

    assert task.run_parameters["multiplex_readout"].get_value() is False
    assert task.run_parameters["max_readout_span_ghz"].value is None
    assert measure_pair.call_count == 16
    assert len(exp.calls) == 16


def test_snapshot_without_multiplex_parameters_measures_pairs(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    del task.run_parameters["multiplex_readout"]
    del task.run_parameters["max_readout_span_ghz"]

    task.run(backend, "0")

    assert len(exp.calls) == 16


def test_multiplex_readout_reads_one_band_per_qubit_with_identical_results(
    monkeypatch,
) -> None:
    legacy_task, legacy_backend = _make_task(monkeypatch, FakeExperiment())
    legacy = legacy_task.run(legacy_backend, "0").raw_result

    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_fake_multiplexing(monkeypatch, task)
    run_result = task.run(backend, "0")
    raw = run_result.raw_result

    # 10.10-10.40 GHz spans 0.30 GHz: one readout group per driven qubit.
    assert [call["qubit"] for call in calls] == ["Q00", "Q01", "Q02", "Q03"]
    assert _group_layout(calls, "Q00") == [
        [("RQ00", 10.10), ("RQ01", 10.20), ("RQ02", 10.30), ("RQ03", 10.40)]
    ]
    for call in calls:
        np.testing.assert_array_equal(call["power_range"], [-15.0, 0.0])
        assert call["n_shots"] == 512
        assert call["shot_interval"] == 1024.0
        assert call["simultaneous_drive"] is True
    assert raw["mapping"].mapped_qids == legacy["mapping"].mapped_qids
    assert raw["mapping"].summary() == legacy["mapping"].summary()
    assert set(raw["spectroscopy"]) == set(legacy["spectroscopy"])
    np.testing.assert_array_equal(raw["power_range"], legacy["power_range"])
    for grid, legacy_grid in zip(raw["traces_by_power"], legacy["traces_by_power"], strict=True):
        np.testing.assert_allclose(np.asarray(grid), np.asarray(legacy_grid))
    published = task.postprocess(backend, "0", run_result).output_parameters
    assert published["resonator_frequency"].value == 10.20


def test_multiplex_readout_splits_bands_wider_than_max_span(monkeypatch) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    task.run_parameters["max_readout_span_ghz"].value = 0.25
    calls = _install_fake_multiplexing(monkeypatch, task)

    raw = task.run(backend, "0").raw_result

    assert _group_layout(calls, "Q02") == [
        [("RQ00", 10.10), ("RQ01", 10.20), ("RQ02", 10.30)],
        [("RQ03", 10.40)],
    ]
    assert len(calls) == 8
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")


def test_multiplex_readout_caps_groups_at_distinct_loaded_channels(monkeypatch) -> None:
    exp = FakeExperiment(qubit_labels=["Q00", "Q01", "Q02"])
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_fake_multiplexing(monkeypatch, task)

    task.run(backend, "0")

    # Q03 is not loaded: three capture channels, and C3 borrows the first free one.
    assert _group_layout(calls, "Q00") == [
        [("RQ00", 10.10), ("RQ01", 10.20), ("RQ02", 10.30)],
        [("RQ00", 10.40)],
    ]
    for call in calls:
        labels = [readout.resonator_label for readout in call["readouts"]]
        assert len(set(labels)) == len(labels)


def test_assigned_channels_are_distinct_for_duplicate_sources() -> None:
    candidates = [
        ResonatorCandidate(index, "1", 10.1 + 0.05 * index, 0.1, None) for index in range(3)
    ]
    labels = {"0": "Q00", "1": "Q01", "2": "Q02", "3": "Q03"}

    groups = assign_readout_groups(candidates, labels, max_span_ghz=0.375)

    assert [[readout.resonator_label for _c, readout in group] for group in groups] == [
        ["RQ01", "RQ00", "RQ02"]
    ]
    assert [readout.readout_qubit_label for _c, readout in groups[0]] == ["Q01", "Q00", "Q02"]


def test_readout_groups_split_over_the_amplitude_cap(caplog) -> None:
    amplitudes = [1.0, 0.316, 0.1, 0.1]
    candidates = [
        ResonatorCandidate(index, str(index), 10.1 + 0.05 * index, amplitude, None)
        for index, amplitude in enumerate(amplitudes)
    ]
    labels = {"0": "Q00", "1": "Q01", "2": "Q02", "3": "Q03"}

    with caplog.at_level("INFO"):
        groups = assign_readout_groups(candidates, labels, max_span_ghz=0.95)

    assert [
        [(readout.resonator_label, readout.readout_amplitude) for _c, readout in group]
        for group in groups
    ] == [[("RQ00", 1.0)], [("RQ01", 0.316), ("RQ02", 0.1), ("RQ03", 0.1)]]
    assert "splits the candidates into 2 readout groups instead of 1" in caplog.text

    caplog.clear()
    with caplog.at_level("INFO"):
        uncapped = assign_readout_groups(
            candidates, labels, max_span_ghz=0.95, max_amplitude_sum=None
        )
    assert [len(group) for group in uncapped] == [4]
    assert "readout amplitude cap" not in caplog.text


def test_multiplex_readout_retries_lower_power_like_pairs(monkeypatch) -> None:
    legacy_task, legacy_backend = _make_task(monkeypatch, CrosstalkAmbiguousExperiment())
    legacy = legacy_task.run(legacy_backend, "0").raw_result

    exp = CrosstalkAmbiguousExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_fake_multiplexing(monkeypatch, task)
    raw = task.run(backend, "0").raw_result

    powers = [np.asarray(call["power_range"]).tolist() for call in calls]
    # Initial sweep, the discarded readout-power retry of C0 and C2, then -25 dB.
    assert powers == [[-15.0, 0.0]] * 8 + [[-25.0]] * 4
    assert [len(call["readouts"]) for call in calls] == [4] * 4 + [2] * 4 + [4] * 4
    assert raw["mapping"].mapped_qids == legacy["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-25.0, -15.0, 0.0])
    assert set(raw["spectroscopy"]) == set(legacy["spectroscopy"])
    assert "Q01@C0@-25dB" in raw["spectroscopy"]


@pytest.mark.parametrize(
    ("span", "match"),
    [
        (0.0, "max_span_ghz must be finite and positive"),
        (float("nan"), "'max_readout_span_ghz' must be finite"),
    ],
)
def test_invalid_readout_span_fails_before_measuring(monkeypatch, span: float, match: str) -> None:
    exp = FakeExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    task.run_parameters["max_readout_span_ghz"].value = span
    calls = _install_fake_multiplexing(monkeypatch, task)

    with pytest.raises(ValueError, match=match):
        task.run(backend, "0")
    assert calls == []
    assert exp.calls == []


class MultiplexOnlyCrosstalkExperiment(CrosstalkAmbiguousExperiment):
    """Q01 and Q02 crosstalk at every power, but only under multiplexed readout."""

    crosstalk_floor_db = -np.inf

    def __init__(self) -> None:
        super().__init__()
        self.multiplexed = False
        self.modes: list[str] = []

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.modes.append("multiplexed" if self.multiplexed else "pair")
        if self.multiplexed:
            return super().qubit_spectroscopy(target, **kwargs)
        return FakeExperiment.qubit_spectroscopy(self, target, **kwargs)


def _install_flagged_multiplexing(
    monkeypatch: pytest.MonkeyPatch,
    task: CheckResonatorQubitMapping,
    *,
    allow_pairs: bool,
) -> list[dict[str, Any]]:
    """Fake multiplexing that flags the experiment while a multiplexed readout runs."""
    measure_pair = task._measure_pair
    calls = _install_fake_multiplexing(monkeypatch, task)
    if allow_pairs:
        monkeypatch.setattr(task, "_measure_pair", measure_pair)
    fake = mapping_measurement.multiplexed_qubit_spectroscopy

    def flagged(exp: MultiplexOnlyCrosstalkExperiment, *args: Any, **kwargs: Any) -> Any:
        exp.multiplexed = True
        try:
            return fake(exp, *args, **kwargs)
        finally:
            exp.multiplexed = False

    monkeypatch.setattr(mapping_measurement, "multiplexed_qubit_spectroscopy", flagged)
    return calls


def test_persistent_multiplexed_crosstalk_falls_back_to_single_pairs(monkeypatch, caplog) -> None:
    exp = MultiplexOnlyCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)
    monkeypatch.setattr(mapping_measurement, "run_logger", lambda fallback: fallback)

    with caplog.at_level("INFO", logger=mapping_measurement.logger.name):
        run_result = task.run(backend, "0")

    # Initial powers, the discarded readout-power retry of the two ambiguous columns, and
    # both drive-power retries stay ambiguous when multiplexed.
    assert [np.asarray(call["power_range"]).tolist() for call in calls] == (
        [[-15.0, 0.0]] * 8 + [[-25.0]] * 4 + [[-35.0]] * 4
    )
    # Only the two crosstalk-ambiguous rows are remeasured, at the lowest initial power.
    assert exp.modes == ["multiplexed"] * 56 + ["pair"] * 8
    pairs = exp.calls[56:]
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    for _target, kwargs in pairs:
        np.testing.assert_array_equal(kwargs["power_range"], [-15.0])
    assert "falling back to single-pair readout for Q01, Q02" in caplog.text
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0])
    assert len(raw["traces_by_power"]) == 1
    assert not any(key.endswith("dB") for key in raw["spectroscopy"])
    published = task.postprocess(backend, "1", run_result).output_parameters
    assert published["resonator_frequency"].value == 10.10


def test_single_pair_fallback_that_does_not_improve_keeps_multiplexed_result(
    monkeypatch,
) -> None:
    exp = MultiplexOnlyCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)
    monkeypatch.setattr(
        MultiplexOnlyCrosstalkExperiment,
        "qubit_spectroscopy",
        CrosstalkAmbiguousExperiment.qubit_spectroscopy,
    )

    raw = task.run(backend, "0").raw_result

    # Both readouts stay ambiguous, so the multiplexed result with its retries is kept.
    np.testing.assert_array_equal(raw["power_range"], [-35.0, -25.0, -15.0, 0.0])
    assert "Q01@C0@-35dB" in raw["spectroscopy"]
    # The fallback stepped down from -15 dB on the ambiguous rows and never tried 0 dB.
    pairs = exp.calls[56:]  # after the multiplexed sweeps and retries
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    assert [np.asarray(kwargs["power_range"]).tolist() for _t, kwargs in pairs] == (
        [[-15.0]] * 8 + [[-25.0]] * 8 + [[-35.0]] * 8
    )


def test_multiplex_missing_dip_ambiguity_does_not_fall_back(monkeypatch) -> None:
    # Q00 responds only on C0, which the much stronger Q01 claims: no candidate to retry.
    exp = FakeExperiment(
        {("Q00", 10.10): 0.3, ("Q01", 10.10): 2.0, ("Q02", 10.30): 0.5, ("Q03", 10.40): 0.5}
    )
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    calls = _install_fake_multiplexing(monkeypatch, task)  # pair measurements fail

    outcome = task.run(backend, "0").raw_result["mapping"].outcomes["0"]

    assert (outcome.status, outcome.candidate_position) == ("ambiguous", None)
    assert len(calls) == 4


def test_single_resonator_readout_groups_do_not_fall_back(monkeypatch) -> None:
    exp = MultiplexOnlyCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    task.run_parameters["max_readout_span_ghz"].value = 0.05
    calls = _install_flagged_multiplexing(monkeypatch, task, allow_pairs=False)

    raw = task.run(backend, "0").raw_result

    assert all(len(call["readouts"]) == 1 for call in calls)
    assert set(exp.modes) == {"multiplexed"}
    assert has_crosstalk_ambiguity(raw["mapping"])


def test_pair_fallback_reuses_columns_already_read_out_alone(monkeypatch) -> None:
    exp = MultiplexOnlyCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    task.run_parameters["max_readout_span_ghz"].value = 0.25  # C0-C2 together, C3 alone
    calls = _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    run_result = task.run(backend, "0")

    assert _group_layout(calls, "Q00")[0] == [("RQ00", 10.10), ("RQ01", 10.20), ("RQ02", 10.30)]
    pairs = [
        kwargs
        for (_target, kwargs), mode in zip(exp.calls, exp.modes, strict=True)
        if mode == "pair"
    ]
    # Only the ambiguous rows on the three multiplexed columns, at the lowest initial power.
    assert len(pairs) == 6
    assert {kwargs["readout_frequency"] for kwargs in pairs} == {10.10, 10.20, 10.30}
    for kwargs in pairs:
        np.testing.assert_array_equal(kwargs["power_range"], [-15.0])
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0])
    assert set(raw["spectroscopy"]) == {
        f"{label}@C{index}" for label in TRUE_RESONATOR for index in range(4)
    }
    for row, label in enumerate(TRUE_RESONATOR):
        # The reused entry still holds both initial powers; -15 dB is the first.
        _frequencies, reused = extract_phase_traces(raw["spectroscopy"][f"{label}@C3"], 2)
        np.testing.assert_array_equal(raw["traces_by_power"][0][row][3], reused[0])


def _pair_calls(exp: MultiplexOnlyCrosstalkExperiment) -> list[tuple[str, dict[str, Any]]]:
    return [call for call, mode in zip(exp.calls, exp.modes, strict=True) if mode == "pair"]


class SilentQubitMultiplexCrosstalkExperiment(MultiplexOnlyCrosstalkExperiment):
    """Q00 never responds; Q01 and Q02 crosstalk only under multiplexed readout."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if target != "Q00":
            return result
        noise = self._rng.normal(0.0, 0.02, result["data"].shape)
        return {**result, "data": noise}


def test_pair_fallback_remeasures_only_crosstalk_ambiguous_rows(monkeypatch) -> None:
    exp = SilentQubitMultiplexCrosstalkExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    raw = task.run(backend, "0").raw_result

    pairs = _pair_calls(exp)
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    assert len(pairs) == 8
    mapping = raw["mapping"]
    assert mapping.outcomes["0"].status == "no_response"
    assert mapping.mapped_qids == ("1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0])
    # Mapped Q03 and silent Q00 keep their multiplexed spectroscopy at both initial powers.
    for label in ("Q00", "Q03"):
        for index in range(4):
            np.testing.assert_array_equal(
                raw["spectroscopy"][f"{label}@C{index}"]["power_range"], [-15.0, 0.0]
            )
    np.testing.assert_array_equal(raw["spectroscopy"]["Q01@C0"]["power_range"], [-15.0])


class PairCrosstalkAboveFloorExperiment(MultiplexOnlyCrosstalkExperiment):
    """Single-pair readout shows the Q01-Q02 crosstalk only at -15 dB and above."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        if self.multiplexed:
            return super().qubit_spectroscopy(target, **kwargs)
        self.modes.append("pair")
        self.crosstalk_floor_db = -15.0
        try:
            return CrosstalkAmbiguousExperiment.qubit_spectroscopy(self, target, **kwargs)
        finally:
            del self.crosstalk_floor_db


def test_pair_fallback_steps_down_from_lowest_power_and_stops_when_resolved(
    monkeypatch,
) -> None:
    exp = PairCrosstalkAboveFloorExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    raw = task.run(backend, "0").raw_result

    pairs = _pair_calls(exp)
    # -15 dB stays ambiguous, -25 dB resolves it: neither -35 dB nor 0 dB is measured.
    assert [np.asarray(kwargs["power_range"]).tolist() for _t, kwargs in pairs] == (
        [[-15.0]] * 8 + [[-25.0]] * 8
    )
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    assert not has_crosstalk_ambiguity(raw["mapping"])
    np.testing.assert_array_equal(raw["power_range"], [-25.0, -15.0])
    assert "Q01@C0@-25dB" in raw["spectroscopy"]


class WeakPairQubitExperiment(MultiplexOnlyCrosstalkExperiment):
    """Under single-pair readout Q02 responds only at 0 dB."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if self.multiplexed or target != "Q02":
            return result
        rows = [
            row if power >= 0.0 else self._rng.normal(0.0, 0.02, row.size)
            for row, power in zip(result["data"], result["power_range"], strict=True)
        ]
        return {**result, "data": np.vstack(rows)}


def test_pair_fallback_retries_a_silent_remeasured_qubit_at_higher_power(monkeypatch) -> None:
    exp = WeakPairQubitExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    raw = task.run(backend, "0").raw_result

    pairs = _pair_calls(exp)
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    assert [np.asarray(kwargs["power_range"]).tolist() for _t, kwargs in pairs] == (
        [[-15.0]] * 8 + [[0.0]] * 8
    )
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0, 0.0])
    assert "Q02@C2@0dB" in raw["spectroscopy"]


class WeakMappedQubitExperiment(MultiplexOnlyCrosstalkExperiment):
    """Q03 responds only at 0 dB, in either readout mode."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if target != "Q03":
            return result
        rows = [
            row if power >= 0.0 else self._rng.normal(0.0, 0.02, row.size)
            for row, power in zip(result["data"], result["power_range"], strict=True)
        ]
        return {**result, "data": np.vstack(rows)}


def test_pair_fallback_keeps_a_weak_qubit_mapped_only_at_higher_power(monkeypatch) -> None:
    exp = WeakMappedQubitExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    run_result = task.run(backend, "0")

    # Q03 maps from the multiplexed 0 dB grid, reused without another sweep.
    pairs = _pair_calls(exp)
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    assert [np.asarray(kwargs["power_range"]).tolist() for _t, kwargs in pairs] == [[-15.0]] * 8
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-15.0, 0.0])
    high = raw["traces_by_power"][1]
    # The remeasured rows' multiplexed 0 dB cells are left out of the solve.
    assert all(high[row][column] is None for row in (1, 2) for column in range(4))
    assert all(high[3][column] is not None for column in range(4))
    assert "3" in raw["windows"]
    for qid in ("0", "1", "2", "3"):
        assert task.postprocess(backend, qid, run_result).validation_error is None


class RetryPowerOnlyQubitExperiment(MultiplexOnlyCrosstalkExperiment):
    """Q03 responds only at -25 dB, in either readout mode."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if target != "Q03":
            return result
        rows = [
            row if np.isclose(power, -25.0) else self._rng.normal(0.0, 0.02, row.size)
            for row, power in zip(result["data"], result["power_range"], strict=True)
        ]
        return {**result, "data": np.vstack(rows)}


def test_pair_fallback_reuses_a_lower_retry_power_a_kept_qubit_needs(monkeypatch) -> None:
    exp = RetryPowerOnlyQubitExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    run_result = task.run(backend, "0")

    # Q01 and Q02 resolve at -15 dB; Q03 maps from the multiplexed -25 dB grid, unswept.
    pairs = _pair_calls(exp)
    assert {target for target, _kwargs in pairs} == {"Q01", "Q02"}
    assert [np.asarray(kwargs["power_range"]).tolist() for _t, kwargs in pairs] == [[-15.0]] * 8
    raw = run_result.raw_result
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")
    np.testing.assert_array_equal(raw["power_range"], [-25.0, -15.0])
    low = raw["traces_by_power"][0]
    assert all(low[row][column] is None for row in (1, 2) for column in range(4))
    # The reused -25 dB cells keep their raw spectroscopy; the blanked ones are left out.
    for column in range(4):
        assert f"Q00@C{column}@-25dB" in raw["spectroscopy"]
        assert f"Q03@C{column}@-25dB" in raw["spectroscopy"]
        assert f"Q01@C{column}@-25dB" not in raw["spectroscopy"]
        assert f"Q02@C{column}@-25dB" not in raw["spectroscopy"]
    assert "3" in raw["windows"]
    for qid in ("0", "1", "2", "3"):
        assert task.postprocess(backend, qid, run_result).validation_error is None


def test_pair_fallback_that_drops_a_published_qubit_is_rejected(monkeypatch, caplog) -> None:
    exp = RetryPowerOnlyQubitExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)
    monkeypatch.setattr(mapping_measurement, "run_logger", lambda fallback: fallback)
    # Without the zero-sweep reuse the fallback maps Q01 and Q02 but loses Q03.
    monkeypatch.setattr(
        mapping_measurement.MappingSweep,
        "_reuse_measured_powers",
        lambda _self, fallback, *_args: fallback,
    )

    with caplog.at_level("INFO", logger=mapping_measurement.logger.name):
        raw = task.run(backend, "0").raw_result

    assert "would stop publishing Q03" in caplog.text
    np.testing.assert_array_equal(raw["power_range"], [-35.0, -25.0, -15.0, 0.0])
    assert "3" in raw["mapping"].mapped_qids
    assert raw["mapping"].outcomes["1"].status == "ambiguous"


def test_rejected_higher_power_leaves_kept_spectroscopy_untouched(monkeypatch) -> None:
    exp = WeakPairQubitExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)
    # Treat every multi-power mapping that includes 0 dB as crosstalk-ambiguous.
    solve = mapping_measurement.MappingSweep._solve
    original = mapping_measurement.has_crosstalk_ambiguity
    flagged: list[Any] = []

    def recording_solve(self: Any, frequencies: Any, powers: Any, *args: Any) -> Any:
        selection = solve(self, frequencies, powers, *args)
        if len(powers) > 1 and np.isclose(powers, 0.0).any():
            flagged.append(selection.mapping)
        return selection

    monkeypatch.setattr(mapping_measurement.MappingSweep, "_solve", recording_solve)
    monkeypatch.setattr(
        mapping_measurement,
        "has_crosstalk_ambiguity",
        lambda mapping: any(mapping is item for item in flagged) or original(mapping),
    )

    raw = task.run(backend, "0").raw_result

    # The 0 dB pair sweep is measured, rejected, and leaves no spectroscopy behind.
    pair_powers = [np.asarray(kwargs["power_range"]).tolist() for _t, kwargs in _pair_calls(exp)]
    assert pair_powers == [[-15.0]] * 8 + [[0.0]] * 8
    np.testing.assert_array_equal(raw["power_range"], [-15.0])
    assert raw["mapping"].mapped_qids == ("0", "1", "3")
    assert not any(key.endswith("@0dB") for key in raw["spectroscopy"])


class ShiftedPairGridExperiment(MultiplexOnlyCrosstalkExperiment):
    """Single-pair readout reports a drive grid shifted from the multiplexed one."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        if self.multiplexed:
            return result
        return {**result, "frequency_range": result["frequency_range"] + 0.001}


def test_pair_fallback_rejects_a_grid_that_differs_from_reused_columns(monkeypatch) -> None:
    exp = ShiftedPairGridExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["multiplex_readout"].value = True
    task.run_parameters["max_readout_span_ghz"].value = 0.25  # C3 alone is reused
    _install_flagged_multiplexing(monkeypatch, task, allow_pairs=True)

    with pytest.raises(ValueError, match="swept different frequencies"):
        task.run(backend, "0")
    assert "pair" in exp.modes


def test_ambiguous_qubit_continues_with_warning_and_keeps_stored_values(monkeypatch) -> None:
    exp = FakeExperiment(UNVERIFIED_RESPONSES)
    task, backend = _make_task(monkeypatch, exp)
    assert task.run_parameters["continue_on_ambiguous"].get_value() is True
    run_result = task.run(backend, "0")

    ambiguous = task.postprocess(backend, "2", run_result)
    silent = task.postprocess(backend, "3", run_result)

    assert run_result.raw_result["mapping"].outcomes["2"].status == "ambiguous"
    assert ambiguous.validation_error is None
    assert ambiguous.output_parameters == {}
    assert len(ambiguous.figures) == 1
    [warning] = ambiguous.warnings
    assert warning.code == "ambiguous_resonator_mapping"
    assert "ambiguous for qid=2" in warning.message
    assert "provisional readout settings" in warning.message
    assert silent.validation_error is not None
    assert "no_response" in silent.validation_error
    assert silent.warnings == []


def test_snapshot_without_continue_on_ambiguous_continues(monkeypatch) -> None:
    exp = FakeExperiment(UNVERIFIED_RESPONSES)
    task, backend = _make_task(monkeypatch, exp)
    del task.run_parameters["continue_on_ambiguous"]

    result = task.postprocess(backend, "2", task.run(backend, "0"))

    assert result.validation_error is None
    assert [warning.code for warning in result.warnings] == ["ambiguous_resonator_mapping"]


class Quel3Experiment(FakeExperiment):
    """A QuEL-3 experiment whose ports hold only the swept target."""

    system_manager = SimpleNamespace(
        backend_kind="quel3",
        backend_controller=SimpleNamespace(
            get_instrument_configuration=lambda: SimpleNamespace(instruments=())
        ),
    )


WIDE_STORED: dict[str, StoredReadout] = {
    "0": (10.000, 0.10, -20.0),
    "1": (10.139, 0.11, -19.0),
    "2": (10.277, 0.12, -18.0),
    "3": (10.416, 0.13, -17.0),
}


@pytest.mark.parametrize(
    ("exp_type", "explicit", "groups"),
    [(FakeExperiment, None, 2), (Quel3Experiment, None, 1), (Quel3Experiment, 0.375, 2)],
    ids=["quel1-default", "quel3-default", "quel3-explicit-override"],
)
def test_multiplexed_readout_span_follows_backend_unless_set(
    monkeypatch, exp_type: type[FakeExperiment], explicit: float | None, groups: int
) -> None:
    responses = {(f"Q{int(qid):02d}", values[0]): 0.5 for qid, values in WIDE_STORED.items()}
    exp = exp_type(responses)
    task, backend = _make_task(monkeypatch, exp, WIDE_STORED)
    task.run_parameters["multiplex_readout"].value = True
    task.run_parameters["max_readout_span_ghz"].value = explicit
    calls = _install_fake_multiplexing(monkeypatch, task)

    task.resolve_run_parameters(backend, "0")
    raw = task.run(backend, "0").raw_result

    expected_span = 0.95 if exp_type is Quel3Experiment and explicit is None else 0.375
    assert task.run_parameters["max_readout_span_ghz"].get_value() == pytest.approx(expected_span)
    assert len(_group_layout(calls, "Q00")) == groups
    assert raw["mapping"].mapped_qids == ("0", "1", "2", "3")


class WeakQubitExperiment(FakeExperiment):
    """MUX10-like: Q00 responds only at 0 dB, and Q02's 0 dB drive couples into every readout."""

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        result = super().qubit_spectroscopy(target, **kwargs)
        frequencies = result["frequency_range"]
        rows = []
        for power, phases in zip(result["power_range"], result["data"], strict=True):
            readout = round(kwargs["readout_frequency"], 6)
            line = 1.0 / (1.0 + ((frequencies - F01[target]) / 0.05) ** 2)
            row = phases.copy()
            if target == "Q00" and power < 0.0:
                row -= self.responses.get((target, readout), 0.0) * line
            if target == "Q02" and power >= 0.0:
                row += 1.5 * line
            rows.append(row)
        return {**result, "data": np.asarray(rows)}


def test_qubit_responding_only_at_higher_power_is_published(monkeypatch) -> None:
    exp = WeakQubitExperiment()
    task, backend = _make_task(monkeypatch, exp)
    task.run_parameters["retry_lower_power_offsets_db"].value = []
    task.run_parameters["readout_power_retry_step"].value = None

    run_result = task.run(backend, "0")
    selection_mapping = run_result.raw_result["mapping"]
    published = task.postprocess(backend, "0", run_result)

    assert selection_mapping.mapped_qids == ("0", "1", "2", "3")
    assert "at 0 dB" in selection_mapping.outcomes["0"].reason
    assert published.validation_error is None
    assert published.output_parameters["resonator_frequency"].value == 10.20


def test_ambiguous_holder_of_a_published_resonator_fails_instead_of_continuing(
    monkeypatch,
) -> None:
    # Q00 maps onto Q01's stored 10.20 GHz resonator and publishes over Q01, which ties
    # between 10.10 and 10.40 and stays ambiguous; keeping 10.20 would put both on it.
    responses = {
        ("Q00", 10.20): 0.5,
        ("Q01", 10.10): 0.3,
        ("Q01", 10.40): 0.3,
        ("Q02", 10.30): 0.5,
    }
    exp = FakeExperiment(responses)
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")

    published = task.postprocess(backend, "0", run_result)
    holder = task.postprocess(backend, "1", run_result)

    assert run_result.raw_result["mapping"].outcomes["1"].status == "ambiguous"
    assert published.validation_error is None
    assert published.output_parameters["resonator_frequency"].value == 10.20
    assert holder.output_parameters == {}
    assert holder.warnings == []
    assert holder.validation_error is not None
    assert "ambiguous for qid=1" in holder.validation_error
    assert "published by qid=0" in holder.validation_error


# Q00 maps to 10.20 GHz; Q01 ties between 10.10 and 10.40 and stays ambiguous.
CLAIMED_HOLDER_RESPONSES = {
    ("Q00", 10.20): 0.5,
    ("Q01", 10.10): 0.3,
    ("Q01", 10.40): 0.3,
    ("Q02", 10.30): 0.5,
}


def _snapshot_task(
    monkeypatch: pytest.MonkeyPatch,
    exp: FakeExperiment,
    snapshot: dict[str, StoredReadout],
    calibration: dict[str, StoredReadout],
) -> tuple[CheckResonatorQubitMapping, QubexBackend]:
    """Measure the explicit ``snapshot`` candidates while the calibration holds ``calibration``."""
    task, backend = _make_task(monkeypatch, exp, calibration)
    task.input_parameters["readout_frequency"].value = None
    task.input_parameters["readout_amplitude"].value = None
    task.run_parameters["resonator_candidates"].value = json.dumps(
        [
            {
                "qid": qid,
                "readout_frequency": frequency,
                "readout_amplitude": amplitude,
                "optimal_power": power,
            }
            for qid, (frequency, amplitude, power) in snapshot.items()
        ]
    )
    return task, backend


def _run_with_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    snapshot: dict[str, StoredReadout],
    calibration: dict[str, StoredReadout],
) -> tuple[Any, Any]:
    exp = FakeExperiment(CLAIMED_HOLDER_RESPONSES)
    task, backend = _snapshot_task(monkeypatch, exp, snapshot, calibration)
    run_result = task.run(backend, "0")
    assert run_result.raw_result["mapping"].outcomes["1"].status == "ambiguous"
    assert task.postprocess(backend, "0", run_result).validation_error is None
    return task.postprocess(backend, "1", run_result), run_result


def test_ambiguous_qubit_fails_when_its_current_resonator_is_published(monkeypatch) -> None:
    # The snapshot gives Q01 10.10 GHz, but the calibration now holds Q00's published 10.20.
    snapshot = {**STORED, "0": (10.20, 0.11, -19.0), "1": (10.10, 0.10, -20.0)}

    holder, run_result = _run_with_snapshot(monkeypatch, snapshot, STORED)

    assert run_result.raw_result["retained_frequencies"]["1"] == 10.20
    assert holder.warnings == []
    assert holder.validation_error is not None
    assert "published by qid=0" in holder.validation_error


def test_ambiguous_qubit_continues_when_only_the_snapshot_conflicts(monkeypatch) -> None:
    # The snapshot gives Q01 Q00's published 10.20 GHz; the calibration now holds 10.10.
    calibration = {**STORED, "0": (10.20, 0.11, -19.0), "1": (10.10, 0.10, -20.0)}

    holder, run_result = _run_with_snapshot(monkeypatch, STORED, calibration)

    assert run_result.raw_result["retained_frequencies"]["1"] == 10.10
    assert holder.validation_error is None
    assert [warning.code for warning in holder.warnings] == ["ambiguous_resonator_mapping"]


# Q01 is not loaded, so it cannot be overridden: whatever resonator it holds is kept.
UNMEASURED_HOLDER_RESPONSES = {
    ("Q00", 10.20): 0.5,
    ("Q02", 10.30): 0.5,
    ("Q03", 10.40): 0.5,
}
HOLDS_10_20 = {**STORED, "0": (10.10, 0.10, -20.0), "1": (10.20, 0.11, -19.0)}
HOLDS_10_10 = {**STORED, "0": (10.20, 0.11, -19.0), "1": (10.10, 0.10, -20.0)}


@pytest.mark.parametrize(
    ("snapshot", "calibration", "withheld"),
    [(HOLDS_10_10, HOLDS_10_20, True), (HOLDS_10_20, HOLDS_10_10, False)],
    ids=["only-calibration-conflicts", "only-snapshot-conflicts"],
)
def test_withholding_follows_what_an_unmeasured_holder_holds_now(
    monkeypatch,
    snapshot: dict[str, StoredReadout],
    calibration: dict[str, StoredReadout],
    withheld: bool,
) -> None:
    exp = FakeExperiment(UNMEASURED_HOLDER_RESPONSES, qubit_labels=["Q00", "Q02", "Q03"])
    task, backend = _snapshot_task(monkeypatch, exp, snapshot, calibration)

    run_result = task.run(backend, "0")
    result = task.postprocess(backend, "0", run_result)

    assert run_result.raw_result["mapping"].mapped_candidate("0").frequency == 10.20
    if withheld:
        assert result.validation_error is not None
        assert "withheld" in result.validation_error
        assert "qid=1" in result.validation_error
    else:
        assert result.validation_error is None
        assert result.output_parameters["resonator_frequency"].value == 10.20


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({"readout_frequency": {"value": 10200, "unit": "MHz"}}, 10.2),
        ({"resonator_frequency": {"value": "10.2", "unit": "GHz"}}, 10.2),
        ({"readout_frequency": {"value": 1.02e10, "unit": "Hz"}}, 10.2),
    ],
    ids=["mhz", "numeric-string-ghz", "hz"],
)
def test_stored_readout_frequency_is_converted_to_ghz(
    stored: dict[str, Any], expected: float
) -> None:
    [readout] = read_stored_readouts(["0"], lambda _qid: stored)

    assert readout.readout_frequency == pytest.approx(expected)


@pytest.mark.parametrize(
    "entry",
    [
        {"value": 10.2},
        {"value": 10.2, "unit": ""},
        {"value": 10.2, "unit": "parsecs"},
        {"value": 10.2, "unit": "ns"},
        10.2,
    ],
    ids=["missing-unit", "empty-unit", "unknown-unit", "time-unit", "bare-number"],
)
def test_stored_readout_frequency_without_a_frequency_unit_is_rejected(entry: Any) -> None:
    with pytest.raises(ValueError, match="readout_frequency"):
        read_stored_readouts(["0"], lambda _qid: {"readout_frequency": entry})


def test_ambiguous_qubit_fails_when_calibration_changes_to_a_published_resonator(
    monkeypatch,
) -> None:
    exp = FakeExperiment(UNVERIFIED_RESPONSES)
    task, backend = _make_task(monkeypatch, exp)
    run_result = task.run(backend, "0")
    # A manual update during the sweep moves ambiguous Q02 onto Q00's published resonator.
    changed = {**STORED, "2": (10.20, 0.12, -18.0)}
    monkeypatch.setattr(
        task,
        "_stored_calibration",
        lambda _backend, qid: _stored_entry(*changed[qid]) if qid in changed else {},
    )

    result = task.postprocess(backend, "2", run_result)

    assert run_result.raw_result["mapping"].outcomes["2"].status == "ambiguous"
    assert result.warnings == []
    assert result.validation_error is not None
    assert "published by qid=0" in result.validation_error
