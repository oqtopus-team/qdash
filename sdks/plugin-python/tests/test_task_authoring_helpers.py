"""The BaseTask authoring helpers: default resolve_inputs, typed accessors, accept and reject."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from pydantic import ValidationError
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskWarning,
    Unit,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


class StoredBackend(BaseBackend):
    """Serves stored calibration per qid and records which store each read used."""

    name = "stored_lab"

    def __init__(
        self,
        qubits: Mapping[str, Mapping[str, Any]] | None = None,
        couplings: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.qubits = dict(qubits or {})
        self.couplings = dict(couplings or {})
        self.reads: list[tuple[str, str]] = []

    @override
    def connect(self) -> None:
        pass

    @override
    def get_instance(self) -> None:
        return None

    @override
    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        self.reads.append(("qubit", qid))
        return self.qubits.get(qid, {})

    @override
    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        self.reads.append(("coupling", qid))
        return self.couplings.get(qid, {})


class HelperTask(BaseTask):
    """Leaves ``name`` empty so the test task is never registered."""

    backend = "stored_lab"
    task_type = "qubit"
    input_spec: ClassVar = {
        "qubit_frequency": InputParameterSpec.required_database(unit=Unit.GHz),
        "t1": InputParameterSpec.database_optional(unit=Unit.us),
        "readout_length": InputParameterSpec.database_or_default(default=512, value_type="int"),
    }
    run_spec: ClassVar = {
        "shots": RunParameterSpec(value_type="int", default=1024),
        "detuning": RunParameterSpec(unit=Unit.MHz, default=0.5),
        "mode": RunParameterSpec(value_type="str", default="fast"),
        "interleaved": RunParameterSpec(value_type="bool", default=True),
        "freq_range": RunParameterSpec(value_type="np.linspace", default=(0.0, 1.0, 5)),
    }
    output_spec: ClassVar = {
        "qubit_frequency": OutputParameterSpec(unit=Unit.GHz, description="Fitted frequency"),
        "t1": OutputParameterSpec(unit=Unit.us),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept()


class CouplingTask(BaseTask):
    backend = "stored_lab"
    task_type = "coupling"
    input_spec: ClassVar = {
        "control_frequency": InputParameterSpec.required_database(
            unit=Unit.GHz, parameter_name="qubit_frequency", qid_role="control"
        ),
        "target_frequency": InputParameterSpec.required_database(
            unit=Unit.GHz, parameter_name="qubit_frequency", qid_role="target"
        ),
        "cr_amplitude": InputParameterSpec.database_optional(qid_role="coupling"),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept()


def _task_with_run(**values: Any) -> HelperTask:
    task = HelperTask()
    for key, value in values.items():
        task.run_parameters[key].value = value
    return task


def _sweep_task(value_type: str, value: Any) -> HelperTask:
    task = HelperTask()
    task.run_parameters["freq_range"].value_type = value_type
    task.run_parameters["freq_range"].value = value
    return task


class TestDefaultResolveInputs:
    def test_resolve_inputs_is_not_abstract(self) -> None:
        assert "resolve_inputs" not in BaseTask.__abstractmethods__
        assert "resolve_inputs" not in HelperTask.__abstractmethods__

    def test_self_inputs_resolve_from_the_qubit_store_in_the_declared_unit(self) -> None:
        backend = StoredBackend(
            qubits={
                "3": {
                    "qubit_frequency": {"value": 5100.0, "unit": "MHz", "task_id": "t-9"},
                    "t1": {"value": 42.0, "unit": "us"},
                }
            }
        )
        task = HelperTask()

        assert task.resolve_inputs(backend, "3") is None

        assert backend.reads == [("qubit", "3")]
        assert task.input_parameters["qubit_frequency"].value == pytest.approx(5.1)
        assert task.input_parameters["qubit_frequency"].task_id == "t-9"
        assert task.input_parameters["t1"].value == 42.0
        assert task.run_parameters["shots"].value == 1024

    def test_control_target_and_coupling_roles_read_their_own_store(self) -> None:
        backend = StoredBackend(
            qubits={
                "0": {"qubit_frequency": {"value": 5.0, "unit": "GHz"}},
                "1": {"qubit_frequency": {"value": 5.5, "unit": "GHz"}},
            },
            couplings={"0-1": {"cr_amplitude": {"value": 0.25}}},
        )
        task = CouplingTask()

        assert task.resolve_inputs(backend, "0-1") is None

        assert sorted(backend.reads) == [("coupling", "0-1"), ("qubit", "0"), ("qubit", "1")]
        assert task.input_parameters["control_frequency"].value == 5.0
        assert task.input_parameters["target_frequency"].value == 5.5
        assert task.input_parameters["cr_amplitude"].value == 0.25

    def test_missing_required_inputs_do_not_raise_and_keep_the_stored_ones(self) -> None:
        backend = StoredBackend(qubits={"2": {"t1": {"value": 30.0, "unit": "us"}}})
        task = HelperTask()

        assert task.resolve_inputs(backend, "2") is None

        assert task.input_parameters["qubit_frequency"].value is None
        assert task.input_parameters["t1"].value == 30.0
        assert task.input_parameters["readout_length"].value == 512

    def test_a_snapshot_skips_the_backend(self) -> None:
        backend = StoredBackend(qubits={"0": {"t1": {"value": 99.0, "unit": "us"}}})
        task = HelperTask()
        task.input_parameters["t1"].value = 12.0
        task.input_parameters_from_snapshot = True

        assert task.resolve_inputs(backend, "0") is None

        assert backend.reads == []
        assert task.input_parameters["t1"].value == 12.0

    def test_a_stored_unit_that_does_not_convert_fails(self) -> None:
        backend = StoredBackend(qubits={"0": {"t1": {"value": 5.0, "unit": "GHz"}}})

        with pytest.raises(ValueError, match="does not convert"):
            HelperTask().resolve_inputs(backend, "0")


class TestRunAccessors:
    def test_scalars(self) -> None:
        task = _task_with_run(shots=2048.0)

        assert task.run_int("shots") == 2048
        assert isinstance(task.run_int("shots"), int)
        assert task.run_float("detuning") == 0.5
        assert task.run_str("mode") == "fast"

    @pytest.mark.parametrize("value", [True, False])
    def test_bools_are_refused(self, value: bool) -> None:
        task = _task_with_run(shots=value, detuning=value)

        with pytest.raises(ValueError, match="bool"):
            task.run_int("shots")
        with pytest.raises(ValueError, match="bool"):
            task.run_float("detuning")

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    def test_non_finite_numbers_are_refused(self, value: float) -> None:
        task = _task_with_run(shots=value, detuning=value)

        with pytest.raises(ValueError, match="finite"):
            task.run_int("shots")
        with pytest.raises(ValueError, match="finite"):
            task.run_float("detuning")

    def test_a_fractional_int_and_wrong_types_are_refused(self) -> None:
        task = _task_with_run(shots=10.5, detuning="fast", mode=3)

        with pytest.raises(ValueError, match="integer"):
            task.run_int("shots")
        with pytest.raises(TypeError, match="number"):
            task.run_float("detuning")
        with pytest.raises(TypeError, match="string"):
            task.run_str("mode")

    def test_an_undeclared_key_names_the_parameter(self) -> None:
        with pytest.raises(KeyError, match="no run parameter 'repetitions'"):
            HelperTask().run_int("repetitions")

    @pytest.mark.parametrize("value", [True, False])
    def test_bool(self, value: bool) -> None:
        result = _task_with_run(interleaved=value).run_bool("interleaved")

        assert result is value

    @pytest.mark.parametrize("value", [0, 1, "true", None])
    def test_non_bools_are_refused_by_run_bool(self, value: Any) -> None:
        task = _task_with_run(interleaved=value)

        with pytest.raises(TypeError, match="must be a bool"):
            task.run_bool("interleaved")

    def test_a_numpy_bool_is_a_bool(self) -> None:
        np = pytest.importorskip("numpy")
        task = HelperTask()
        task.run_parameters["interleaved"] = task.run_parameters["interleaved"].model_construct(
            value_type="bool", value=np.bool_(False)
        )

        assert task.run_bool("interleaved") is False

    @pytest.mark.parametrize("shape", ["0-d", "one-element", "two-element"])
    def test_numpy_bool_arrays_are_refused_by_run_bool(self, shape: str) -> None:
        np = pytest.importorskip("numpy")
        arrays = {
            "0-d": np.array(True),
            "one-element": np.array([True]),
            "two-element": np.array([True, False]),
        }
        task = HelperTask()
        task.run_parameters["interleaved"] = task.run_parameters["interleaved"].model_construct(
            value_type="bool", value=arrays[shape]
        )

        with pytest.raises(TypeError, match="must be a bool"):
            task.run_bool("interleaved")

    def test_a_declared_key_missing_from_a_snapshot_reads_its_default(self) -> None:
        task = HelperTask()
        for key in ("shots", "detuning", "interleaved"):
            del task.run_parameters[key]

        assert task.run_int("shots") == 1024
        assert task.run_float("detuning") == 0.5
        assert task.run_bool("interleaved") is True
        assert "shots" not in task.run_parameters

    def test_an_undeclared_key_missing_from_the_snapshot_still_raises(self) -> None:
        task = HelperTask()
        del task.run_parameters["shots"]

        with pytest.raises(KeyError, match="no run parameter 'repetitions'"):
            task.run_bool("repetitions")


class TestSweeps:
    def test_linspace_includes_the_endpoint(self) -> None:
        task = _sweep_task("np.linspace", (0.0, 1.0, 5))

        assert task.run_sweep("freq_range") == (0.0, 0.25, 0.5, 0.75, 1.0)

    def test_linspace_with_one_point_is_the_start(self) -> None:
        assert _sweep_task("np.linspace", (2.0, 3.0, 1)).run_sweep("freq_range") == (2.0,)

    def test_logspace(self) -> None:
        points = _sweep_task("np.logspace", (0, 2, 3)).run_sweep("freq_range")

        assert points == pytest.approx((1.0, 10.0, 100.0))

    def test_arange_excludes_the_stop(self) -> None:
        points = _sweep_task("np.arange", (0.0, 1.0, 0.25)).run_sweep("freq_range")

        assert points == pytest.approx((0.0, 0.25, 0.5, 0.75))

    def test_descending_arange(self) -> None:
        points = _sweep_task("np.arange", (3.0, 0.0, -1.0)).run_sweep("freq_range")

        assert points == (3.0, 2.0, 1.0)

    def test_range_and_int_sweep(self) -> None:
        task = _sweep_task("range", (0, 10, 3))

        assert task.run_int_sweep("freq_range") == (0, 3, 6, 9)
        assert task.run_sweep("freq_range") == (0.0, 3.0, 6.0, 9.0)

    def test_explicit_list(self) -> None:
        task = _sweep_task("list", [4, 8, 16])

        assert task.run_int_sweep("freq_range") == (4, 8, 16)
        assert task.run_sweep("freq_range") == (4.0, 8.0, 16.0)

    def test_matches_numpy_where_numpy_is_available(self) -> None:
        np = pytest.importorskip("numpy")
        cases = [
            ("np.linspace", (-3.0, 7.0, 11)),
            ("np.logspace", (-1.0, 1.0, 7)),
            ("np.arange", (0.1, 1.0, 0.07)),
        ]
        for value_type, value in cases:
            task = _sweep_task(value_type, value)
            expected = task.run_parameters["freq_range"].get_value()

            assert np.allclose(task.run_sweep("freq_range"), expected, rtol=0, atol=1e-12)
            assert len(task.run_sweep("freq_range")) == len(expected)

    def test_fractional_points_are_not_an_int_sweep(self) -> None:
        with pytest.raises(ValueError, match="integer"):
            _sweep_task("np.linspace", (0.0, 1.0, 3)).run_int_sweep("freq_range")

    @pytest.mark.parametrize(
        ("value_type", "value", "match"),
        [
            ("np.linspace", (0.0, math.nan, 5), "finite"),
            ("np.linspace", (0.0, 1.0, True), "bool"),
            ("np.linspace", (0.0, 1.0, 0), "no points"),
            ("np.linspace", (0.0, 1.0, -2), "negative"),
            ("np.linspace", (0.0, 1.0, 2.5), "integer"),
            ("np.linspace", (0.0, 1.0), "three values"),
            ("np.arange", (0.0, 1.0, 0.0), "zero"),
            ("np.arange", (1.0, 0.0, 0.5), "no points"),
            ("np.logspace", (0.0, 400.0, 3), "finite"),
            ("range", (0, 10, 0), "zero"),
            ("range", (0.5, 10, 1), "integer"),
            ("list", [1.0, math.inf], "finite"),
            ("list", [1.0, False], "bool"),
            ("list", [], "no points"),
            ("float", [1.0, 2.0], "not a sweep"),
        ],
    )
    def test_invalid_sweeps_are_refused(self, value_type: str, value: Any, match: str) -> None:
        with pytest.raises(ValueError, match=match):
            _sweep_task(value_type, value).run_sweep("freq_range")

    def test_a_scalar_is_not_a_sweep(self) -> None:
        with pytest.raises(TypeError, match="sweep"):
            _sweep_task("np.linspace", 3.0).run_sweep("freq_range")


class TestInputAccessors:
    def test_missing_inputs_are_none(self) -> None:
        task = HelperTask()

        assert task.input_float("qubit_frequency") is None
        assert task.input_int("qubit_frequency") is None
        assert task.input_str("t1") is None

    def test_values_and_unit_conversion(self) -> None:
        task = HelperTask()
        task.input_parameters["qubit_frequency"].value = 5.25
        task.input_parameters["readout_length"].value = 1024

        assert task.input_float("qubit_frequency") == 5.25
        assert task.input_float("qubit_frequency", unit=Unit.GHz) == 5.25
        assert task.input_float("qubit_frequency", unit="MHz") == pytest.approx(5250.0)
        assert task.input_float("qubit_frequency", unit=Unit.Hz) == pytest.approx(5.25e9)
        assert task.input_int("readout_length") == 1024

    def test_a_unit_in_another_family_or_without_a_stored_unit_fails(self) -> None:
        task = HelperTask()
        task.input_parameters["qubit_frequency"].value = 5.0
        task.input_parameters["readout_length"].value = 5

        with pytest.raises(ValueError, match="does not convert"):
            task.input_float("qubit_frequency", unit=Unit.ns)
        with pytest.raises(ValueError, match="no unit"):
            task.input_float("readout_length", unit=Unit.ns)

    @pytest.mark.parametrize("value", [True, math.nan, math.inf])
    def test_a_value_set_without_validation_is_refused(self, value: object) -> None:
        task = HelperTask()
        # Assignment skips validation, as a task mutating its model would.
        task.input_parameters["t1"].value = value  # ty: ignore[invalid-assignment]

        with pytest.raises(ValueError, match=r"bool|finite"):
            task.input_float("t1")
        with pytest.raises(ValueError, match=r"bool|finite"):
            task.input_int("t1")

    def test_a_number_is_not_a_string_input(self) -> None:
        task = HelperTask()
        task.input_parameters["t1"].value = 3.0

        with pytest.raises(TypeError, match="string"):
            task.input_str("t1")

    def test_an_undeclared_input_names_the_parameter(self) -> None:
        with pytest.raises(KeyError, match="no input parameter 'flux'"):
            HelperTask().input_float("flux")


class TestAcceptAndReject:
    def test_accept_builds_outputs_from_the_declarations(self) -> None:
        warning = TaskWarning(code="weak_peak", message="The peak is weak")
        figure = b"\x89PNG\r\n\x1a\n"

        result = HelperTask().accept(
            outputs={"qubit_frequency": (5.1, 0.002), "t1": 0},
            figures=[figure],
            raw_data=[[1, 2, 3]],
            warnings=[warning],
            quality_metrics={"r2": 0.98},
        )

        frequency = result.output_parameters["qubit_frequency"]
        assert frequency.value == 5.1
        assert frequency.error == 0.002
        assert frequency.unit == Unit.GHz
        assert frequency.description == "Fitted frequency"
        assert result.output_parameters["t1"].value == 0
        assert result.output_parameters["t1"].error is None
        assert result.figures == [figure]
        assert result.raw_data == [[1, 2, 3]]
        assert result.warnings == [warning]
        assert result.quality_metrics == {"r2": 0.98}
        assert result.validation_error is None

    def test_accept_returns_only_the_outputs_given(self) -> None:
        result = HelperTask().accept(outputs={"t1": 40.0})

        assert set(result.output_parameters) == {"t1"}

    def test_accept_is_batch_safe(self) -> None:
        task = HelperTask()
        before = {name: model.model_copy() for name, model in task.output_parameters.items()}

        first = task.accept(outputs={"qubit_frequency": 5.0})
        second = task.accept(outputs={"qubit_frequency": 6.0})

        assert first.output_parameters["qubit_frequency"].value == 5.0
        assert second.output_parameters["qubit_frequency"].value == 6.0
        assert (
            first.output_parameters["qubit_frequency"]
            is not second.output_parameters["qubit_frequency"]
        )
        assert task.output_parameters == before

    def test_accept_refuses_an_undeclared_output(self) -> None:
        with pytest.raises(ValueError, match="does not declare output 'amplitude'"):
            HelperTask().accept(outputs={"amplitude": 0.1})

    @pytest.mark.parametrize("value", [math.nan, math.inf, True, (1.0, math.nan)])
    def test_accept_refuses_an_invalid_measurement(self, value: Any) -> None:
        with pytest.raises(ValidationError):
            HelperTask().accept(outputs={"t1": value})

    def test_accept_refuses_a_malformed_pair(self) -> None:
        with pytest.raises(ValueError, match="pair"):
            HelperTask().accept(outputs={"t1": (1.0, 0.1, 0.2)})  # ty: ignore[invalid-argument-type]

    def test_reject_keeps_diagnostics_and_no_outputs(self) -> None:
        warning = TaskWarning(code="weak_peak", message="The peak is weak")

        result = HelperTask().reject(
            "no peak found",
            figures=[b"\x89PNG\r\n\x1a\n"],
            raw_data=["trace"],
            warnings=[warning],
            quality_metrics={"r2": 0.3},
        )

        assert result.output_parameters == {}
        assert result.validation_error == "no peak found"
        assert result.figures == [b"\x89PNG\r\n\x1a\n"]
        assert result.raw_data == ["trace"]
        assert result.warnings == [warning]
        assert result.quality_metrics == {"r2": 0.3}

    def test_reject_needs_a_reason(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            HelperTask().reject("")


class TestIsMuxLevel:
    def test_defaults_to_false_and_a_subclass_can_set_it(self) -> None:
        class MuxTask(HelperTask):
            is_mux_level: ClassVar[bool] = True

        assert BaseTask.is_mux_level is False
        assert HelperTask().is_mux_level is False
        assert MuxTask.is_mux_level is True
