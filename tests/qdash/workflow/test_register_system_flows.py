"""Tests for built-in Prefect deployment registration metadata."""

import logging
from typing import Any

import httpx
import pytest

from qdash.workflow import register_system_flows as register_module
from qdash.workflow.register_system_flows import get_system_flows, register_system_flows


def test_system_flow_registration_includes_legacy_and_agent_deployments() -> None:
    """Worker startup registers both built-in deployments."""
    by_name = {item["deployment_name"]: item for item in get_system_flows()}

    assert by_name["system-single-task"] == {
        "file_path": "/app/qdash/workflow/service/single_task_flow.py",
        "flow_function_name": "single_task_executor",
        "deployment_name": "system-single-task",
    }
    assert by_name["system-calibration-pipeline"] == {
        "file_path": "/app/qdash/workflow/service/pipeline_flow.py",
        "flow_function_name": "calibration_pipeline",
        "deployment_name": "system-calibration-pipeline",
    }
    assert by_name["system-candidate-apply"] == {
        "file_path": "/app/qdash/workflow/service/agent_candidate_apply_flow.py",
        "flow_function_name": "agent_candidate_apply",
        "deployment_name": "system-candidate-apply",
    }


@pytest.mark.asyncio
async def test_register_system_flows_logs_deployment_service_rejection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A non-2xx reply is logged with the deployment, status and body before raising."""
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(400, text="Flow function 'x' not found")
    )
    real_client = httpx.AsyncClient

    def client_with_transport(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=transport, **kwargs)

    monkeypatch.setattr(register_module.httpx, "AsyncClient", client_with_transport)

    with (
        caplog.at_level(logging.ERROR, logger=register_module.logger.name),
        pytest.raises(httpx.HTTPStatusError),
    ):
        await register_system_flows()

    first_name = get_system_flows()[0]["deployment_name"]
    assert any(
        first_name in record.getMessage()
        and "HTTP 400" in record.getMessage()
        and "Flow function 'x' not found" in record.getMessage()
        for record in caplog.records
    )
