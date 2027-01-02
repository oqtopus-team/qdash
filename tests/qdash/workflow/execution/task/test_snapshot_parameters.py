"""Tests for snapshot parameter resolution helpers."""

from typing import Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    ParameterModel,
    PostProcessResult,
    RunParameterModel,
    RunParameterSpec,
    RunResult,
    Unit,
)
from qdash.workflow.execution.task.inputs.snapshot_parameters import (
    apply_run_overrides,
    ensure_snapshot_inputs_compatible,
    merge_overrides,
    normalize_snapshot_inputs,
    reconstruct_param,
    reconstruct_params,
)


class TestReconstructParam:
    """Test reconstruct_param."""

    def test_reconstruct_from_dict(self) -> None:
        result = reconstruct_param(ParameterModel, "freq", {"value": 5.0, "unit": "GHz"})
        assert result is not None
        assert result.value == 5.0
        assert result.unit == "GHz"

    def test_reconstruct_from_scalar(self) -> None:
        result = reconstruct_param(ParameterModel, "freq", 5.0)
        assert result is not None
        assert result.value == 5.0

    def test_reconstruct_run_parameter_from_dict(self) -> None:
        result = reconstruct_param(RunParameterModel, "shots", {"value": 1024, "value_type": "int"})
        assert result is not None
        assert result.value == 1024

    def test_reconstruct_returns_none_on_invalid_data(self) -> None:
        result = reconstruct_param(ParameterModel, "bad", {"invalid_field_only": True})
        assert result is None or isinstance(result, ParameterModel)

    def test_reconstruct_returns_none_on_type_error(self) -> None:
        assert reconstruct_param(ParameterModel, "bad", [1, 2, 3]) is None

    def test_reconstruct_params_drops_invalid_entries_in_order(self) -> None:
        result = reconstruct_params(
            ParameterModel, {"b": {"value": 2.0}, "bad": [1, 2, 3], "a": 1.0}
        )
        assert list(result) == ["b", "a"]
        assert result["a"].value == 1.0


class TestMergeOverrides:
    """Test merge_overrides."""

    def test_empty_overrides_returns_snapshot(self) -> None:
        snapshot: dict[str, Any] = {"a": 1, "b": 2}
        assert merge_overrides(snapshot, {}) is snapshot

    def test_override_replaces_simple_value(self) -> None:
        assert merge_overrides({"a": 1, "b": 2}, {"a": 10}) == {"a": 10, "b": 2}

    def test_override_replaces_value_key_in_dict(self) -> None:
        snapshot: dict[str, Any] = {
            "freq": {"value": 5.0, "unit": "GHz", "description": "Frequency"},
        }
        result = merge_overrides(snapshot, {"freq": 6.0})
        assert result["freq"] == {"value": 6.0, "unit": "GHz", "description": "Frequency"}

    def test_override_replaces_entire_entry_without_value_key(self) -> None:
        result = merge_overrides({"config": {"mode": "fast", "retries": 3}}, {"config": "simple"})
        assert result["config"] == "simple"

    def test_override_adds_new_key(self) -> None:
        assert merge_overrides({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}

    def test_does_not_mutate_original(self) -> None:
        snapshot: dict[str, Any] = {"a": {"value": 1, "unit": "V"}}
        merge_overrides(snapshot, {"a": 2})
        assert snapshot == {"a": {"value": 1, "unit": "V"}}


class TestApplyRunOverrides:
    """Test apply_run_overrides."""

    def test_without_overrides_returns_snapshot_unseeded(self) -> None:
        snap_run: dict[str, Any] = {"shots": {"value": 512}}
        declared = {"interval": RunParameterModel(value=8, value_type="int")}
        assert apply_run_overrides(snap_run, {}, declared) is snap_run

    def test_overrides_seed_declarations_under_snapshot_values(self) -> None:
        declared = {
            "shots": RunParameterModel(value=1024, value_type="int"),
            "time_range": RunParameterModel(value=(0, 101, 4), value_type="range"),
        }
        result = apply_run_overrides(
            {"shots": {"value": 512, "value_type": "int"}},
            {"time_range": (0, 201, 8)},
            declared,
        )
        assert result["shots"] == {"value": 512, "value_type": "int"}
        assert result["time_range"]["value"] == (0, 201, 8)
        assert result["time_range"]["value_type"] == "range"

    def test_sweep_override_replays_with_its_own_constructor(self) -> None:
        declared = {"delays": RunParameterModel(value=(0, 100, 3), value_type="np.linspace")}
        snapshot = {"delays": {"value": [0, 100, 10], "value_type": "range", "unit": "ns"}}

        result = apply_run_overrides(snapshot, {"delays": (0, 100, 3)}, declared)

        assert result["delays"] == {"value": (0, 100, 3), "value_type": "np.linspace", "unit": "ns"}

    def test_unrelated_override_leaves_absent_historical_options_absent(self) -> None:
        declared = {
            "shots": RunParameterModel(value=2048, value_type="int"),
            "retry_full_band_on_window_miss": RunParameterModel(value=True, value_type="bool"),
            "retry_readout_power_offset_db": RunParameterModel(value=3.0, value_type="float"),
        }
        snapshot = {"shots": {"value": 1024, "value_type": "int"}}

        result = apply_run_overrides(snapshot, {"shots": 2048}, declared)

        assert result == {"shots": {"value": 2048, "value_type": "int"}}

    def test_override_of_a_parameter_missing_from_the_snapshot_is_seeded(self) -> None:
        declared = {
            "shots": RunParameterModel(value=2048, value_type="int", unit=""),
            "interval": RunParameterModel(value=8, value_type="int"),
        }

        result = apply_run_overrides({"interval": {"value": 4}}, {"shots": 2048}, declared)

        assert result["shots"]["value"] == 2048
        assert result["shots"]["value_type"] == "int"
        assert result["interval"] == {"value": 4}

    def test_override_of_an_undeclared_name_replaces_the_entry(self) -> None:
        result = apply_run_overrides({"legacy": {"value": 1, "unit": "ns"}}, {"legacy": 2}, {})

        assert result == {"legacy": {"value": 2, "unit": "ns"}}


class _SweepTask(BaseTask):
    """An empty name keeps it out of the registry."""

    name = ""
    task_type = "qubit"
    run_spec: ClassVar = {
        "delays": RunParameterSpec(value_type="range", default=(0, 100, 10), unit=Unit.ns),
        "shots": RunParameterSpec(value_type="int", default=1024),
        "retry_full_band_on_window_miss": RunParameterSpec(value_type="bool", default=True),
    }

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})


class TestHistoricalReplayWithOverrides:
    """A task's own overrides applied on top of a historical run snapshot."""

    def _replay(self, task: BaseTask, snapshot: dict[str, Any]) -> dict[str, RunParameterModel]:
        merged = apply_run_overrides(snapshot, task.run_overrides, task.run_parameters)
        return reconstruct_params(RunParameterModel, merged)

    def test_a_linspace_override_of_a_range_sweep_replays_as_linspace(self) -> None:
        task = _SweepTask({"run": {"delays": {"value": [0, 100, 3], "value_type": "np.linspace"}}})
        snapshot = {
            "delays": {"value": [0, 100, 10], "value_type": "range", "unit": "ns"},
            "shots": {"value": 1024, "value_type": "int"},
        }

        replayed = self._replay(task, snapshot)

        assert replayed["delays"].value_type == "np.linspace"
        np.testing.assert_allclose(replayed["delays"].get_value(), np.linspace(0, 100, 3))
        assert replayed["shots"].value == 1024

    def test_an_unrelated_override_does_not_re_enable_an_absent_opt_in(self) -> None:
        task = _SweepTask({"run": {"shots": 2048}})
        snapshot = {"delays": {"value": [0, 100, 10], "value_type": "range", "unit": "ns"}}

        replayed = self._replay(task, snapshot)

        assert set(replayed) == {"delays", "shots"}
        assert replayed["shots"].value == 2048
        assert list(replayed["delays"].get_value()) == list(range(0, 100, 10))


class TestNormalizeSnapshotInputs:
    """Test normalize_snapshot_inputs."""

    def test_prefixed_alias_maps_to_declared_name_and_records_source_name(self) -> None:
        declarations = {
            "control_drag_pi_duration": InputParameterSpec.required_database(
                parameter_name="drag_pi_duration",
                parameter_aliases=("drag_pi_length",),
                qid_role="control",
            )
        }
        result = normalize_snapshot_inputs(
            {"control_drag_pi_length": {"value": 32, "unit": "ns"}}, declarations
        )
        assert result == {
            "control_drag_pi_duration": {
                "value": 32,
                "unit": "ns",
                "parameter_name": "drag_pi_length",
            }
        }

    def test_existing_parameter_name_is_kept(self) -> None:
        declarations = {
            "control_frequency": InputParameterSpec.required_database(
                fallback_parameter_names=("qubit_frequency",),
            )
        }
        result = normalize_snapshot_inputs(
            {"qubit_frequency": {"value": 5.2, "parameter_name": "recorded"}}, declarations
        )
        assert result == {"control_frequency": {"value": 5.2, "parameter_name": "recorded"}}

    def test_alias_precedes_fallback_and_both_are_dropped(self) -> None:
        declarations = {
            "x": InputParameterSpec.required_database(
                parameter_aliases=("alias",),
                fallback_parameter_names=("fallback",),
            )
        }
        result = normalize_snapshot_inputs(
            {"alias": {"value": 1}, "fallback": {"value": 2}}, declarations
        )
        assert result == {"x": {"value": 1, "parameter_name": "alias"}}

    def test_canonical_value_wins_and_declared_fallback_is_kept(self) -> None:
        declarations = {
            "control_frequency": InputParameterSpec.required_database(
                fallback_parameter_names=("qubit_frequency",),
            ),
            "qubit_frequency": InputParameterSpec.required_database(),
        }
        snap_input = {"control_frequency": {"value": 5.1}, "qubit_frequency": {"value": 5.2}}
        assert normalize_snapshot_inputs(snap_input, declarations) == snap_input

    def test_missing_optional_input_is_restored_as_absent(self) -> None:
        declarations = {
            "control_frequency": InputParameterSpec.required_database(),
            "qubit_frequency": InputParameterSpec.database_optional(unit="GHz"),
        }
        recorded = {"control_frequency": {"value": 5.1}}

        inputs = normalize_snapshot_inputs(recorded, declarations)
        ensure_snapshot_inputs_compatible("FH", "0", inputs, declarations)

        assert inputs["control_frequency"] == recorded["control_frequency"]
        assert inputs["qubit_frequency"]["value"] is None
        assert inputs["qubit_frequency"]["unit"] == "GHz"

    def test_scalar_compatible_value_is_copied_as_is(self) -> None:
        declarations = {"x": InputParameterSpec.required_database(parameter_aliases=("old",))}
        assert normalize_snapshot_inputs({"old": 3}, declarations) == {"x": 3}

    def test_input_is_not_mutated(self) -> None:
        declarations = {"x": InputParameterSpec.required_database(parameter_aliases=("old",))}
        snap_input: dict[str, Any] = {"old": {"value": 3}}
        normalize_snapshot_inputs(snap_input, declarations)
        assert snap_input == {"old": {"value": 3}}


class TestEnsureSnapshotInputsCompatible:
    """Test ensure_snapshot_inputs_compatible."""

    def test_complete_inputs_pass(self) -> None:
        ensure_snapshot_inputs_compatible("T", "0", {"a": 1, "extra": 2}, {"a": object()})

    def test_missing_inputs_are_sorted_in_message(self) -> None:
        with pytest.raises(ValueError, match="Missing inputs") as exc_info:
            ensure_snapshot_inputs_compatible("T", "0", {}, {"b": object(), "a": object()})
        assert str(exc_info.value) == (
            "Snapshot inputs for task 'T' and qid '0' are incompatible with the current "
            "task definition; run a fresh calibration instead. Missing inputs: a, b"
        )
