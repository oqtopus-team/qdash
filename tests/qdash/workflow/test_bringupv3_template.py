"""Tests for the Bring-up v3 template."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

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


def test_bringupv3_runs_the_bringupv2_tasks() -> None:
    assert [call.model_dump() for call in bringupv3_module.BRINGUPV3_TASKS] == [
        call.model_dump() for call in bringupv2_module.BRINGUPV2_TASKS
    ]


@pytest.mark.parametrize(("value", "expected"), [(None, 3), (1, 1), (9, 9), (16, 16)])
def test_bringupv3_passes_mux_chunk_size_to_bringup(
    monkeypatch: pytest.MonkeyPatch, value: int | None, expected: int
) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)
    flow = bringupv3_module.bringupv3
    result = (
        flow(username="alice", chip_id="144Q", mux_ids=list(range(9)))
        if value is None
        else flow(username="alice", chip_id="144Q", mux_ids=list(range(9)), mux_chunk_size=value)
    )

    assert [step.name for step in result["steps"]] == ["configure_all", "bringup"]
    assert result["steps"][1].mux_chunk_size == expected
    assert result["steps"][1].execution_mode == "parallel_by_mux"


def test_bringupv3_rejects_a_non_positive_chunk_size(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    with pytest.raises(ValueError, match="mux_chunk_size"):
        bringupv3_module.bringupv3(username="alice", chip_id="144Q", mux_ids=[0], mux_chunk_size=0)


def test_bringupv3_requires_explicit_mux_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    with pytest.raises(ValueError, match="mux_ids is required"):
        bringupv3_module.bringupv3(username="alice", chip_id="144Q")


def test_mux_chunk_size_round_trips_through_the_pipeline_spec() -> None:
    spec = BringUp(mux_chunk_size=16).to_spec()

    assert spec == {"type": "BringUp", "mux_chunk_size": 16}
    step = BringUpStep.model_validate(spec)
    assert step.mux_chunk_size == 16
    built = build_step(step)
    assert isinstance(built, RuntimeBringUp)
    assert built.mux_chunk_size == 16
    # The default is omitted from dumps so existing specs keep their plan digest.
    default = BringUpStep.model_validate({"type": "BringUp"})
    assert "mux_chunk_size" not in default.model_dump(mode="json")
    built_default = build_step(default)
    assert isinstance(built_default, RuntimeBringUp)
    assert built_default.mux_chunk_size == 1
    with pytest.raises(ValueError, match="mux_chunk_size"):
        BringUpStep.model_validate({"type": "BringUp", "mux_chunk_size": 0})
    with pytest.raises(ValueError, match="mux_chunk_size"):
        BringUp(mux_chunk_size=0)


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
    assert "mux_chunk_size" in entry["description"]


def test_bringupv3_documents_its_experimental_status_and_chunk_values() -> None:
    module_doc = bringupv3_module.__doc__ or ""
    docstring = bringupv3_module.bringupv3.__doc__ or ""
    assert "Experimental: do not use in production." in module_doc
    assert "Experimental: do not use in production." in docstring
    for value in ("``1``", "``3``", "``9``", "``16``"):
        assert value in docstring
