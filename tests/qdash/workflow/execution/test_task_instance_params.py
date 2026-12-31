"""Tests for resolving task instance parameters without an runner."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from qdash.workflow import sweep
from qdash.workflow.execution.config import ExecutionConfig
from qdash.workflow.execution.runner import ExecutionRunner
from qdash.workflow.planning.task_parameters import (
    ResolvedTaskInstanceParams,
    normalize_task_parameters,
    resolve_task_instance_params,
    should_update_calibration_parameters,
)

BACKEND = "qubex_emulator"
TASK = "CheckRabi"


def _resolve(
    *,
    default_run_parameters: dict[str, Any] | None = None,
    task_parameters: dict[str, Any] | None = None,
    parameters: dict[str, Any] | None = None,
    task_name: str = TASK,
) -> ResolvedTaskInstanceParams:
    return resolve_task_instance_params(
        task_name,
        BACKEND,
        default_run_parameters=default_run_parameters or {},
        task_parameters=normalize_task_parameters(task_parameters or {}),
        parameters=parameters,
    )


class TestResolveTaskInstanceParams:
    def test_call_settings_win_over_task_defaults(self) -> None:
        params = _resolve(
            task_parameters={TASK: {"run": {"shots": 256, "interval": 1000}}},
            parameters={"run": {"shots": 512}},
        )

        assert params["run"]["shots"]["value"] == 512
        assert params["run"]["interval"]["value"] == 1000

    def test_nested_shared_defaults_win_over_flat_ones(self) -> None:
        flat = {"value": 1024, "value_type": "int"}
        nested = {"value": 2048, "value_type": "int"}
        params = _resolve(
            default_run_parameters={
                "shots": flat,
                TASK: {"shots": nested, "update_calibration_parameters": False},
                "CheckT1": {"shots": {"value": 1, "value_type": "int"}},
            },
        )

        assert params["run_parameters"] == {"shots": nested}

    def test_malformed_shared_defaults_are_skipped(self) -> None:
        params = _resolve(default_run_parameters={"shots": 1024, TASK: {"shots": 2048}})

        assert params["run_parameters"] == {}

    def test_undeclared_call_setting_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="does not declare run parameter 'bogus'"):
            _resolve(parameters={"run": {"bogus": 1}})

    def test_shared_value_overridden_for_the_task_is_not_type_checked(self) -> None:
        params = _resolve(
            default_run_parameters={"time_range": {"value": 100, "value_type": "float"}},
            parameters={"run": {"time_range": sweep.range(0, 51, 2)}},
        )

        assert params["run"]["time_range"]["value_type"] == "range"

    def test_unregistered_task_skips_validation(self) -> None:
        params = _resolve(task_name="NotATask", parameters={"run": {"bogus": 1}})

        assert params["run"]["bogus"]["value"] == 1


class TestShouldUpdateCalibrationParameters:
    @pytest.mark.parametrize(
        ("task_default", "call", "expected"),
        [
            (None, None, True),
            (False, None, False),
            (False, True, True),
            (None, False, False),
        ],
    )
    def test_call_then_task_default_then_true(
        self, task_default: bool | None, call: bool | None, expected: bool
    ) -> None:
        defaults = (
            {} if task_default is None else {TASK: {"update_calibration_parameters": task_default}}
        )
        parameters = None if call is None else {"update_calibration_parameters": call}

        assert (
            should_update_calibration_parameters(
                TASK,
                task_parameters=normalize_task_parameters(defaults),
                parameters=parameters,
            )
            is expected
        )


def _config(**overrides: Any) -> ExecutionConfig:
    return ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name=BACKEND,
        **overrides,
    )


class TestGitHubConfigPull:
    def test_pull_callback_records_commit(self) -> None:
        pull = MagicMock(return_value="abc123")
        config = _config(note={})
        runner = ExecutionRunner(config, github_pull_fn=pull)

        runner._pull_github_config(MagicMock())

        pull.assert_called_once_with()
        assert config.note == {"config_commit_id": "abc123"}

    def test_pull_callback_without_commit_leaves_note(self) -> None:
        config = _config(note={})
        runner = ExecutionRunner(config, github_pull_fn=lambda: None)

        runner._pull_github_config(MagicMock())

        assert config.note == {}

    def test_without_source_warns(self) -> None:
        run_logger = MagicMock()

        ExecutionRunner(_config(note={}))._pull_github_config(run_logger)

        run_logger.warning.assert_called_once()
