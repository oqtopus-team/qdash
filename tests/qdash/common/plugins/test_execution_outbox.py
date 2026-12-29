"""Only committed, project-scoped execution events reach the MCP inbox."""

import json
from pathlib import Path

import pytest

from qdash.common.plugins.events import emit_event
from qdash.plugin_sdk import ExecutionCompletedEvent, ExecutionStartedEvent


@pytest.mark.parametrize("phase", ["started", "completed", "failed", "cancelled"])
def test_execution_phase(phase: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_MCP_EVENT_INBOX", str(tmp_path))
    fields = {"execution_id": "run1", "project_id": "p", "username": "private"}
    emit_event(
        ExecutionStartedEvent(**fields)
        if phase == "started"
        else ExecutionCompletedEvent(**fields, status=phase)
    )
    (file,) = tmp_path.glob("*.json")
    body = json.loads(file.read_text())
    assert body.pop("timestamp").endswith("+00:00")
    assert body == {"execution_id": "run1", "project_id": "p", "name": f"execution.{phase}"}


def test_missing_inbox_and_unknown_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_MCP_EVENT_INBOX", str(tmp_path / "missing"))
    emit_event(ExecutionStartedEvent(execution_id="e", project_id="p"))
    monkeypatch.setenv("QDASH_MCP_EVENT_INBOX", str(tmp_path))
    emit_event(ExecutionStartedEvent(execution_id="e"))
    emit_event(ExecutionCompletedEvent(execution_id="e", project_id="p", status="cancelling"))
    assert not list(tmp_path.iterdir())
