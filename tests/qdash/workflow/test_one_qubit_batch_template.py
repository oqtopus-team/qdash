"""Tests for the 1Q Calibration (batch) template."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from qdash.api.services.flow.flow_metadata import declared_session_name
from qdash.api.services.flow.validation import validate_flow_code
from qdash.datamodel.task_call import StepCalls, normalize_calls
from qdash.workflow.service._internal.mux_execution import parallel_batch_preflight_problems
from qdash.workflow.service.steps import FilterByStatus, OneQubit
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings

batch_module = importlib.import_module("qdash_qubex.templates.one_qubit_batch")
one_qubit_module = importlib.import_module("qdash_qubex.templates.one_qubit")

FakeCalibService = fake_session_class()


def _run(monkeypatch: pytest.MonkeyPatch, module: Any, function: str, **kwargs: Any) -> Any:
    install_fake_session(monkeypatch, module, FakeCalibService)
    return getattr(module, function)(username="alice", chip_id="64Q", **kwargs)


@pytest.mark.parametrize("check_only", [False, True])
def test_the_batch_template_runs_the_one_qubit_task_lists(
    monkeypatch: pytest.MonkeyPatch, check_only: bool
) -> None:
    batch = _run(monkeypatch, batch_module, "one_qubit_batch", mux_ids=[0], check_only=check_only)
    reference = _run(monkeypatch, one_qubit_module, "one_qubit", mux_ids=[0], check_only=check_only)

    assert [type(step) for step in batch["steps"]] == [type(step) for step in reference["steps"]]
    assert len(batch["steps"]) == (1 if check_only else 3)
    for step, expected in zip(batch["steps"], reference["steps"], strict=True):
        if isinstance(step, FilterByStatus):
            continue
        assert step.step_id == expected.step_id
        assert effective_settings(step.tasks) == effective_settings(expected.tasks)
    assert (
        batch["kwargs"]["default_run_parameters"] == reference["kwargs"]["default_run_parameters"]
    )


@pytest.mark.parametrize("value", [None, 1, 4])
def test_both_stages_run_in_parallel_batch_with_the_worker_cap(
    monkeypatch: pytest.MonkeyPatch, value: int | None
) -> None:
    result = _run(
        monkeypatch, batch_module, "one_qubit_batch", mux_ids=[0, 1], max_parallel_workers=value
    )

    stages = [step for step in result["steps"] if isinstance(step, OneQubit)]
    assert [stage.step_id for stage in stages] == ["one_qubit_check", "one_qubit_fine_tune"]
    for stage in stages:
        assert stage.execution_mode == "parallel_batch"
        assert stage.max_parallel_workers == value
    assert isinstance(result["targets"], MuxTargets)


def test_explicit_qids_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run(monkeypatch, batch_module, "one_qubit_batch", qids=["0", "4"])

    assert isinstance(result["targets"], QubitTargets)
    assert result["targets"].qids == ["0", "4"]


def test_targets_are_required(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="mux_ids or qids is required"):
        _run(monkeypatch, batch_module, "one_qubit_batch")


def test_a_non_positive_worker_cap_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="max_parallel_workers"):
        _run(monkeypatch, batch_module, "one_qubit_batch", mux_ids=[0], max_parallel_workers=0)


def test_every_call_passes_the_parallel_batch_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    import qdash_qubex.tasks  # noqa: F401  # registers the Qubex tasks

    result = _run(monkeypatch, batch_module, "one_qubit_batch", mux_ids=[0])

    for stage in (step for step in result["steps"] if isinstance(step, OneQubit)):
        plan = StepCalls(step_id=stage.step_id, calls=normalize_calls(stage.tasks))
        assert parallel_batch_preflight_problems(plan, {}, "qubex") == []


def test_the_source_passes_flow_validation() -> None:
    module_file = batch_module.__file__
    assert module_file is not None
    code = Path(module_file).read_text(encoding="utf-8")

    validate_flow_code(code, "one_qubit_batch")
    assert declared_session_name(code, "one_qubit_batch") == "1Q Calibration (batch)"


def test_the_template_is_listed_as_experimental() -> None:
    module_file = batch_module.__file__
    assert module_file is not None
    templates = json.loads(Path(module_file).with_name("templates.json").read_text())

    entry = next(template for template in templates if template["id"] == "one_qubit_batch")
    one_qubit_entry = next(template for template in templates if template["id"] == "one_qubit")
    assert set(entry) == set(one_qubit_entry)
    assert entry["filename"] == "one_qubit_batch.py"
    assert entry["function_name"] == "one_qubit_batch"
    assert entry["backend"] == "qubex"
    assert entry["category"] == "experimental"
    assert entry["description"].startswith("Experimental: do not use in production.")
    for term in ("parallel_batch", "parallel_by_round", "max_parallel_workers", "check_only"):
        assert term in entry["description"]


def test_the_docstrings_explain_the_difference_from_one_qubit() -> None:
    module_doc = batch_module.__doc__ or ""
    docstring = batch_module.one_qubit_batch.__doc__ or ""
    assert "Experimental: do not use in production." in module_doc
    assert "parallel_by_round" in module_doc
    assert "one local slot of every MUX at a time" in module_doc
    assert "QDASH_MAX_PARALLEL_WORKERS" in docstring
    assert "max_parallel_workers" in docstring
