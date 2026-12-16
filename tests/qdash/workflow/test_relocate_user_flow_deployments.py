"""Relocating saved-flow deployments registered from shared files to the MongoDB pull step.

The payload Prefect receives is checked against real Prefect in ``test_user_flow_storage.py``;
here the pytest process's Prefect stub stands in for the client.
"""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from qdash.workflow import relocate_user_flow_deployments as relocation
from qdash.workflow.relocate_user_flow_deployments import (
    LegacyUserFlowDeployment,
    legacy_user_flow,
    relocate_user_flow_deployments,
)


def _deployment(
    name: str = "project-1-my_flow",
    entrypoint: str | None = "user_flows/project-1/my_flow.py:run_flow",
    *,
    path: str | None = "/app/qdash/workflow",
    pull_steps: list[dict[str, Any]] | None = None,
) -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(), name=name, entrypoint=entrypoint, path=path, pull_steps=pull_steps
    )


def test_a_legacy_deployment_names_its_project_flow_and_function() -> None:
    assert legacy_user_flow(_deployment()) == LegacyUserFlowDeployment(
        project_id="project-1", name="my_flow", flow_function_name="run_flow"
    )


def test_the_project_id_comes_from_the_deployment_name_not_the_sanitized_directory() -> None:
    deployment = _deployment(
        name="team.a-my_flow", entrypoint="user_flows/team_a/my_flow.py:my_flow"
    )

    flow = legacy_user_flow(deployment)

    assert flow is not None
    assert flow.project_id == "team.a"


def test_an_absolute_legacy_entrypoint_is_recognized() -> None:
    deployment = _deployment(
        entrypoint="/home/op/qdash/src/qdash/workflow/user_flows/project-1/my_flow.py:my_flow"
    )

    assert legacy_user_flow(deployment) == LegacyUserFlowDeployment(
        project_id="project-1", name="my_flow", flow_function_name="my_flow"
    )


@pytest.mark.parametrize(
    "deployment",
    [
        _deployment(
            entrypoint="my_flow.py:run_flow",
            path=None,
            pull_steps=[{"qdash.workflow.user_flow_storage.pull_user_flow": {}}],
        ),
        _deployment(
            name="system-single-task", entrypoint="service/_internal/flows/single_task_flow.py:run"
        ),
        _deployment(entrypoint=None),
        _deployment(name="project-1-other_flow"),
        _deployment(name="project-2-my_flow"),
        _deployment(name="-my_flow", entrypoint="user_flows/_/my_flow.py:run_flow"),
        _deployment(entrypoint="user_flows/project-1/../my_flow.py:run_flow"),
    ],
    ids=[
        "already-relocated",
        "system-flow",
        "no-entrypoint",
        "name-mismatch",
        "project-mismatch",
        "empty-project",
        "path-traversal",
    ],
)
def test_other_deployments_are_left_alone(deployment: Any) -> None:
    assert legacy_user_flow(deployment) is None


def _client(deployments: list[Any]) -> Any:
    return SimpleNamespace(
        read_deployments=AsyncMock(return_value=deployments),
        update_deployment=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_relocation_updates_legacy_deployments_in_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(relocation, "relocation_update", lambda flow: ("update", flow))
    legacy = _deployment()
    system = _deployment(
        name="system-single-task", entrypoint="service/_internal/flows/single_task_flow.py:run"
    )
    client = _client([legacy, system])

    stats = await relocate_user_flow_deployments(client)

    assert (stats.relocated, stats.skipped, stats.failed) == (1, 1, 0)
    client.update_deployment.assert_awaited_once_with(
        legacy.id,
        (
            "update",
            LegacyUserFlowDeployment(
                project_id="project-1", name="my_flow", flow_function_name="run_flow"
            ),
        ),
    )


@pytest.mark.asyncio
async def test_a_failed_update_is_logged_and_the_rest_continue(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(relocation, "relocation_update", lambda flow: flow)
    first = _deployment()
    second = _deployment(
        name="project-1-other_flow", entrypoint="user_flows/project-1/other_flow.py:run"
    )
    client = _client([first, second])
    client.update_deployment.side_effect = [RuntimeError("prefect is down"), None]

    with caplog.at_level(logging.ERROR, logger=relocation.logger.name):
        stats = await relocate_user_flow_deployments(client)

    assert (stats.relocated, stats.skipped, stats.failed) == (1, 0, 1)
    assert client.update_deployment.await_count == 2
    assert "Failed to relocate deployment 'project-1-my_flow'" in caplog.text


@pytest.mark.asyncio
async def test_relocation_reads_every_page_of_the_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relocation, "_PAGE_SIZE", 2)
    pages = [
        [_deployment(name="system-a", entrypoint=None)] * 2,
        [_deployment(name="system-b", entrypoint=None)],
    ]
    client = _client([])
    client.read_deployments.side_effect = pages

    stats = await relocate_user_flow_deployments(client)

    assert stats.skipped == 3
    offsets = [call.kwargs["offset"] for call in client.read_deployments.await_args_list]
    assert offsets == [0, 2]


@pytest.mark.asyncio
async def test_main_never_fails_worker_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def unreachable() -> Any:
        raise ConnectionError("prefect-server is not up")

    monkeypatch.setattr(relocation, "get_client", unreachable)

    with caplog.at_level(logging.ERROR, logger=relocation.logger.name):
        await relocation.main()

    assert "continuing startup" in caplog.text
