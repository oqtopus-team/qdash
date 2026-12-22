"""Tests for the shared QubexTask helpers that replace per-task boilerplate."""

from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.plugin_sdk import InputParameterModel, RunParameterModel
from qdash_qubex.tasks._multiplexed.sweep import (
    DEFAULT_MAX_READOUT_SPAN_GHZ,
    QUEL3_MAX_READOUT_SPAN_GHZ,
    max_readout_span_ghz,
    record_default_max_readout_span,
)
from qdash_qubex.tasks._runtime.parameter_overrides import (
    restored_entries,
    session_parameter_overrides,
)
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import CheckAdaptiveChevron
from qdash_qubex.tasks.one_qubit_coarse.check_chevron import CheckChevron
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_t1 import CheckT1
from qdash_qubex.tasks.one_qubit_fine.check_adaptive_ef_chevron import CheckAdaptiveEFChevron
from qdash_qubex.tasks.one_qubit_fine.check_adaptive_fh_chevron import CheckAdaptiveFHChevron
from qdash_qubex.tasks.one_qubit_fine.check_ef_chevron import CheckEFChevron
from qdash_qubex.tasks.one_qubit_fine.check_fh_chevron import CheckFHChevron

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend


class _Experiment:
    """Qubex session double holding per-label amplitudes and recording frequency changes."""

    def __init__(self) -> None:
        self.params = SimpleNamespace(
            readout_amplitude={"Q00": 0.01}, control_amplitude={"Q00": 0.05}
        )
        self.frequency_log: list[tuple[str, dict[str, float]]] = []

    def get_qubit_label(self, qid: int) -> str:
        return f"Q{qid:02d}"

    @contextmanager
    def modified_frequencies(self, frequencies: dict[str, float]) -> Generator[None, None, None]:
        self.frequency_log.append(("enter", dict(frequencies)))
        try:
            yield
        finally:
            self.frequency_log.append(("exit", dict(frequencies)))


def _backend(exp: object) -> "QubexBackend":
    return cast("QubexBackend", SimpleNamespace(get_instance=lambda: exp))


@pytest.mark.parametrize(
    "task_type",
    [CheckChevron, CheckAdaptiveEFChevron, CheckAdaptiveFHChevron, CheckEFChevron, CheckFHChevron],
)
def test_single_qubit_chevrons_report_no_batch_support(task_type: type[QubexTask]) -> None:
    assert task_type.supports_batch_run() is False


def test_adaptive_chevron_keeps_its_batch_support() -> None:
    assert CheckAdaptiveChevron.supports_batch_run() is True


def test_session_overrides_apply_inside_and_restore_after_the_block() -> None:
    exp = _Experiment()
    task = CheckT1()

    with task.session_overrides(
        _backend(exp),
        readout_amplitude={"Q00": 0.2, "Q01": 0.3},
        control_amplitude={"Q00": 0.07},
        frequencies={"Q00": 5.1, "RQ00": 6.2},
    ):
        assert exp.params.readout_amplitude == {"Q00": 0.2, "Q01": 0.3}
        assert exp.params.control_amplitude == {"Q00": 0.07}
        assert exp.frequency_log == [("enter", {"Q00": 5.1, "RQ00": 6.2})]

    # Q01 was not in the session before, so it is removed rather than kept.
    assert exp.params.readout_amplitude == {"Q00": 0.01}
    assert exp.params.control_amplitude == {"Q00": 0.05}
    assert exp.frequency_log[-1] == ("exit", {"Q00": 5.1, "RQ00": 6.2})


def test_session_overrides_restore_when_the_measurement_raises() -> None:
    exp = _Experiment()

    with (
        pytest.raises(RuntimeError, match="measurement failed"),
        CheckT1().session_overrides(
            _backend(exp),
            readout_amplitude={"Q00": 0.2, "Q01": 0.3},
            control_amplitude={"Q00": 0.07},
            frequencies={"Q00": 5.1},
        ),
    ):
        raise RuntimeError("measurement failed")

    assert exp.params.readout_amplitude == {"Q00": 0.01}
    assert exp.params.control_amplitude == {"Q00": 0.05}
    assert [event for event, _ in exp.frequency_log] == ["enter", "exit"]


def test_session_overrides_without_values_leave_the_session_untouched() -> None:
    exp = _Experiment()

    with session_parameter_overrides(exp):
        pass

    assert exp.params.readout_amplitude == {"Q00": 0.01}
    assert exp.frequency_log == []


def test_restored_entries_restore_into_a_store_replaced_during_the_block() -> None:
    holder = SimpleNamespace(store={"Q00": 0.01})

    with restored_entries(lambda: holder.store, {"Q00": 0.2}):
        # Some Qubex helpers replace the whole per-label dictionary while they run.
        holder.store = dict(holder.store)
        holder.store["Q00"] = 0.5

    assert holder.store == {"Q00": 0.01}


def test_control_frequency_override_only_for_a_changed_frequency() -> None:
    exp = _Experiment()
    qubit = SimpleNamespace(frequency=5.0)
    cast("Any", exp).experiment_system = SimpleNamespace(
        quantum_system=SimpleNamespace(get_qubit=lambda _label: qubit)
    )
    task = CheckT1()

    task.input_parameters["control_frequency"] = InputParameterModel(value=5.0, unit="GHz")
    assert task._control_frequency_override(_backend(exp), "0") == {}

    task.input_parameters["control_frequency"] = InputParameterModel(value=5.2, unit="GHz")
    assert task._control_frequency_override(_backend(exp), "0") == {"Q00": 5.2}


def test_coupling_labels_follow_the_session_qubit_labels() -> None:
    task = CheckT1()
    backend = _backend(_Experiment())

    assert task.get_coupling_labels(backend, "3-12") == ("Q03", "Q12")
    assert task.get_coupling_label(backend, "3-12") == "Q03-Q12"


@pytest.mark.parametrize("qid", ["3", "3-", "-3", "1-2-3"])
def test_coupling_labels_reject_a_qubit_id(qid: str) -> None:
    with pytest.raises(ValueError, match="control-target"):
        CheckT1().get_coupling_labels(_backend(_Experiment()), qid)


def test_run_value_falls_back_to_the_declared_default_for_old_snapshots() -> None:
    task = CheckControlAmplitude()
    task.run_parameters["min_r2"] = RunParameterModel(value=0.9, value_type="float")
    task.run_parameters.pop("allow_adjacent_multiplex")
    task.run_parameters["max_readout_span_ghz"].value = None

    assert task._run_value("min_r2") == 0.9
    assert (
        task._run_value("allow_adjacent_multiplex")
        == CheckControlAmplitude.run_spec["allow_adjacent_multiplex"].default
    )
    assert task._run_value("max_readout_span_ghz") is None


def test_build_output_parameters_leaves_the_task_outputs_unchanged() -> None:
    task = CheckAdaptiveChevron()
    before = {name: model.model_copy() for name, model in task.output_parameters.items()}

    outputs = task.build_output_parameters("exec-1", {"qubit_frequency": 4.2})

    assert outputs["qubit_frequency"].value == 4.2
    assert {model.execution_id for model in outputs.values()} == {"exec-1"}
    assert outputs["qubit_frequency"] is not task.output_parameters["qubit_frequency"]
    for name, model in task.output_parameters.items():
        assert model.value == before[name].value
        assert model.execution_id == before[name].execution_id


def test_max_readout_span_prefers_the_explicit_value() -> None:
    quel3 = SimpleNamespace(system_manager=SimpleNamespace(backend_kind="quel3"))

    assert max_readout_span_ghz(0.25, quel3) == 0.25
    assert max_readout_span_ghz(None, quel3) == QUEL3_MAX_READOUT_SPAN_GHZ
    assert max_readout_span_ghz(None, SimpleNamespace()) == DEFAULT_MAX_READOUT_SPAN_GHZ


@pytest.mark.parametrize(("multiplexed", "recorded"), [(True, True), (False, False)])
def test_default_readout_span_is_recorded_only_when_multiplexing(
    multiplexed: bool, recorded: bool
) -> None:
    parameter = RunParameterModel(value=None, value_type="float")
    calls: list[str] = []

    def get_exp() -> Any:
        calls.append("exp")
        return SimpleNamespace()

    record_default_max_readout_span(
        {"max_readout_span_ghz": parameter}, multiplexed=multiplexed, get_exp=get_exp
    )

    expected = DEFAULT_MAX_READOUT_SPAN_GHZ if recorded else None
    assert parameter.value == expected
    assert calls == (["exp"] if recorded else [])


def test_ramsey_run_logs_without_a_prefect_run_context(monkeypatch: pytest.MonkeyPatch) -> None:
    exp = _Experiment()
    qubit = SimpleNamespace(frequency=5.0)
    exp_any = cast("Any", exp)
    exp_any.experiment_system = SimpleNamespace(
        quantum_system=SimpleNamespace(get_qubit=lambda _label: qubit)
    )
    axes: dict[str, Any] = {}

    def ramsey_experiment(**kwargs: Any) -> Any:
        axes[kwargs["second_rotation_axis"]] = dict(exp.params.readout_amplitude)
        return SimpleNamespace(data={"Q00": SimpleNamespace(r2=0.9)})

    exp_any.ramsey_experiment = ramsey_experiment
    task = CheckRamsey()
    task.input_parameters["readout_amplitude"] = InputParameterModel(value=0.2)
    task.input_parameters["control_frequency"] = InputParameterModel(value=5.0, unit="GHz")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)

    result = task.run(_backend(exp), "0")

    assert result.r2 == {"0": 0.9}
    assert axes == {"X": {"Q00": 0.2}, "Y": {"Q00": 0.2}}
    assert exp.params.readout_amplitude == {"Q00": 0.01}
