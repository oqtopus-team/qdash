"""Tests for the Bring-up v3 template."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from qdash.api.services.flow.flow_metadata import declared_session_name
from qdash.api.services.flow.validation import validate_flow_code
from qdash.calibration import BringUp
from qdash.datamodel.calibration_pipeline import BringUpStep
from qdash.workflow.service._internal.spec_builder import build_step
from qdash.workflow.service.steps.bringup import BringUp as RuntimeBringUp
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)

bringupv3_module = importlib.import_module("qdash_qubex.templates.bringupv3")
bringupv2_module = importlib.import_module("qdash_qubex.templates.bringupv2")

FakeCalibService = fake_session_class()


def test_bringupv3_runs_the_bringupv2_tasks_split_into_two_steps() -> None:
    assert [call.name for call in bringupv3_module.BRINGUPV3_BATCH_TASKS] == [
        "CheckResonatorSpectroscopy",
        "CheckResonatorQubitMapping",
        "CheckQubitSpectroscopy",
        "CheckControlAmplitude",
    ]
    assert [call.name for call in bringupv3_module.BRINGUPV3_MUX_TASKS] == [
        "CheckAdaptiveChevron",
    ]
    assert [call.model_dump() for call in bringupv3_module.BRINGUPV3_TASKS] == [
        call.model_dump() for call in bringupv2_module.BRINGUPV2_TASKS
    ]


@pytest.mark.parametrize("value", [None, 1, 3, 7, 16])
def test_bringupv3_builds_a_batch_step_and_a_per_mux_step(
    monkeypatch: pytest.MonkeyPatch, value: int | None
) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)
    flow = bringupv3_module.bringupv3
    muxes = [6, 8, 9, 10, 15, 16, 21, 22, 27]
    result = (
        flow(username="alice", chip_id="144Q", mux_ids=muxes)
        if value is None
        else flow(username="alice", chip_id="144Q", mux_ids=muxes, max_parallel_workers=value)
    )

    assert [step.name for step in result["steps"]] == [
        "configure_all",
        "bringup_batch",
        "bringup_mux",
    ]
    _, batch, per_mux = result["steps"]
    assert isinstance(batch, RuntimeBringUp)
    assert batch.execution_mode == "parallel_batch"
    assert batch.max_parallel_workers == value
    assert [call.name for call in batch.tasks] == [
        "CheckResonatorSpectroscopy",
        "CheckResonatorQubitMapping",
        "CheckQubitSpectroscopy",
        "CheckControlAmplitude",
    ]
    assert isinstance(per_mux, RuntimeBringUp)
    assert per_mux.execution_mode == "parallel_by_mux"
    assert per_mux.max_parallel_workers is None
    assert [call.name for call in per_mux.tasks] == [
        call.name for call in bringupv3_module.BRINGUPV3_MUX_TASKS
    ]


def test_bringupv3_rejects_a_non_positive_worker_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    with pytest.raises(ValueError, match="max_parallel_workers"):
        bringupv3_module.bringupv3(
            username="alice", chip_id="144Q", mux_ids=[0], max_parallel_workers=0
        )


@pytest.mark.parametrize("removed", ["execution_mode", "mux_chunk_size"])
def test_bringupv3_has_no_mode_or_chunk_size_parameter(
    monkeypatch: pytest.MonkeyPatch, removed: str
) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)
    # Untyped, because the call passes a parameter the flow signature does not declare.
    flow: Any = bringupv3_module.bringupv3

    with pytest.raises(TypeError, match=removed):
        flow(username="alice", chip_id="144Q", mux_ids=[0], **{removed: 3})


def test_bringupv3_requires_explicit_mux_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    with pytest.raises(ValueError, match="mux_ids is required"):
        bringupv3_module.bringupv3(username="alice", chip_id="144Q")


def test_max_parallel_workers_round_trips_through_the_pipeline_spec() -> None:
    spec = BringUp(execution_mode="parallel_batch", max_parallel_workers=16).to_spec()

    assert spec == {
        "type": "BringUp",
        "execution_mode": "parallel_batch",
        "max_parallel_workers": 16,
    }
    step = BringUpStep.model_validate(spec)
    built = build_step(step)
    assert isinstance(built, RuntimeBringUp)
    assert built.max_parallel_workers == 16
    # Unset is omitted from dumps so existing specs keep their plan digest.
    unset = BringUpStep.model_validate({"type": "BringUp", "execution_mode": "parallel_batch"})
    assert "max_parallel_workers" not in unset.model_dump(mode="json")
    built_unset = build_step(unset)
    assert isinstance(built_unset, RuntimeBringUp)
    assert built_unset.max_parallel_workers is None
    default = BringUpStep.model_validate({"type": "BringUp"})
    assert "max_parallel_workers" not in default.model_dump(mode="json")


@pytest.mark.parametrize(
    "fields",
    [
        {"execution_mode": "parallel_batch", "max_parallel_workers": 0},
        {"max_parallel_workers": 4},
    ],
)
def test_the_server_rejects_an_invalid_worker_cap(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"max_parallel_workers|greater than or equal"):
        BringUpStep.model_validate({"type": "BringUp", **fields})


def test_bringupv3_source_passes_flow_validation() -> None:
    module_file = bringupv3_module.__file__
    assert module_file is not None
    code = Path(module_file).read_text(encoding="utf-8")

    validate_flow_code(code, "bringupv3")
    assert declared_session_name(code, "bringupv3") == "Bring-up v3"


def test_bringupv3_is_listed_as_an_experimental_template() -> None:
    module_file = bringupv3_module.__file__
    assert module_file is not None
    templates = json.loads(Path(module_file).with_name("templates.json").read_text())

    entry = next(template for template in templates if template["id"] == "bringupv3")
    bringup_entry = next(template for template in templates if template["id"] == "bringup")
    assert set(entry) == set(bringup_entry)
    assert entry["filename"] == "bringupv3.py"
    assert entry["function_name"] == "bringupv3"
    assert entry["backend"] == "qubex"
    assert entry["name"] == "Bring-up v3 (Experimental)"
    assert entry["category"] == "experimental"
    assert entry["description"].startswith("Experimental: do not use in production.")
    for term in ("parallel_batch", "max_parallel_workers", "parallel_by_mux"):
        assert term in entry["description"]
    assert "mux_chunk_size" not in entry["description"]
    assert (
        "CheckResonatorSpectroscopy, CheckResonatorQubitMapping, CheckQubitSpectroscopy and "
        "CheckControlAmplitude in parallel_batch mode"
    ) in entry["description"]
    assert "runs CheckAdaptiveChevron per MUX" in entry["description"]


def test_bringupv3_batch_tasks_pass_the_parallel_batch_preflight() -> None:
    from qdash.datamodel.task_call import StepCalls, normalize_calls
    from qdash.workflow.service._internal.mux_execution import (
        parallel_batch_preflight_problems,
    )

    plan = StepCalls(
        step_id="bringup_batch",
        calls=normalize_calls(bringupv3_module.BRINGUPV3_BATCH_TASKS),
    )

    assert parallel_batch_preflight_problems(plan, {}, "qubex") == []


def test_bringupv3_documents_its_status_and_worker_values() -> None:
    module_doc = bringupv3_module.__doc__ or ""
    docstring = bringupv3_module.bringupv3.__doc__ or ""
    assert "Experimental: do not use in production." in module_doc
    assert "Experimental: do not use in production." in docstring
    assert "QDASH_MAX_PARALLEL_WORKERS" in docstring
    for value in ("``None``", "``1``", "``3``", "``7``"):
        assert value in docstring


def test_bringupv3_batch_step_runs_resonator_tasks_per_mux_and_qubit_tasks_per_qubit() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from qdash.datamodel.task_call import StepCalls, normalize_calls
    from qdash.workflow.service._internal.mux_execution import cross_mux_batch_call_ids

    plan = StepCalls(
        step_id="bringup_batch",
        calls=normalize_calls(bringupv3_module.BRINGUPV3_BATCH_TASKS),
    )
    session: Any = SimpleNamespace(backend_name="qubex", task_parameters={})

    mux_level, qubit_level = cross_mux_batch_call_ids(session, plan, MagicMock())

    assert mux_level == {"CheckResonatorSpectroscopy", "CheckResonatorQubitMapping"}
    assert qubit_level == {"CheckQubitSpectroscopy", "CheckControlAmplitude"}
