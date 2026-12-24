"""The pull step that materializes a saved flow from MongoDB on the worker."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from qdash.common.user_flows import PULL_USER_FLOW_STEP
from qdash.repository import MongoFlowRepository
from qdash.workflow.user_flow_storage import UserFlowSourceError, pull_user_flow

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = Path(__file__).with_name("user_flow_pull_step_contract.py")
SOURCE = "from prefect import flow\n\n\n@flow\ndef my_flow():\n    pass\n"


def _save(code: str = SOURCE) -> None:
    MongoFlowRepository().create_flow(
        project_id="project-1",
        name="my_flow",
        username="alice",
        chip_id="chip-1",
        description="",
        flow_function_name="my_flow",
        default_parameters={},
        file_path="project-1/my_flow.py",
        deployment_id="deployment-1",
        tags=[],
        code=code,
    )


def test_the_step_path_names_this_function() -> None:
    module, _, name = PULL_USER_FLOW_STEP.rpartition(".")
    assert module == pull_user_flow.__module__
    assert name == pull_user_flow.__name__


def test_pull_writes_the_stored_source_into_the_working_directory(
    init_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save()
    monkeypatch.chdir(tmp_path)

    output = pull_user_flow("project-1", "my_flow")

    assert output == {"directory": str(tmp_path)}
    assert (tmp_path / "my_flow.py").read_text(encoding="utf-8") == SOURCE


@pytest.mark.parametrize("name", ["../my_flow", "sub/my_flow", "my_flow.py", "", "my flow"])
def test_pull_rejects_a_name_that_is_not_a_file_name(
    init_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(UserFlowSourceError, match="Invalid flow name"):
        pull_user_flow("project-1", name)

    assert list(tmp_path.iterdir()) == []


def test_pull_reports_an_unknown_flow(
    init_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(UserFlowSourceError, match="not found in project 'project-2'"):
        pull_user_flow("project-2", "my_flow")

    assert list(tmp_path.iterdir()) == []


def test_pull_reports_a_flow_without_stored_source(
    init_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(code="")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(UserFlowSourceError, match="has no stored source"):
        pull_user_flow("project-1", "my_flow")

    assert list(tmp_path.iterdir()) == []


def test_real_prefect_runs_the_step_and_loads_the_registered_entrypoint() -> None:
    """The pytest process stubs Prefect, so the contract runs in its own interpreter.

    The API URL points at a closed port so no server is started or contacted.
    """
    environment = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "PREFECT_API_URL": "http://127.0.0.1:9/api",
    }
    completed = subprocess.run(  # noqa: S603 - runs a file from this repository
        [sys.executable, str(CONTRACT)],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    observed: dict[str, Any] = json.loads(completed.stdout.strip().splitlines()[-1])

    assert observed["directory"] == observed["workdir"]
    assert "my_flow.py" in observed["files"]
    assert observed["flow_name"] == "pulled-flow"
    assert observed["result"] == 6
    pull_steps = [{PULL_USER_FLOW_STEP: {"project_id": "project-1", "name": "my_flow"}}]
    assert observed["create"] == {
        "entrypoint": "my_flow.py:my_flow",
        "path": None,
        "pull_steps": pull_steps,
    }
    assert observed["update"] == {
        "entrypoint": "my_flow.py:f",
        "path": None,
        "pull_steps": pull_steps,
    }
