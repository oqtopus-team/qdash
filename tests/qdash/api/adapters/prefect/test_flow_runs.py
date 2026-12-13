"""Tests for the Prefect implementation of ``FlowRunController``."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from qdash.api.adapters.prefect import flow_runs
from qdash.api.adapters.prefect.flow_runs import PrefectFlowRunClient

# Prefect is stubbed in tests, so the Cancelling state is replaced by this marker.
_CANCELLING = object()


def _run(run_id: uuid.UUID, state: str | None, **fields: Any) -> SimpleNamespace:
    return SimpleNamespace(
        id=run_id,
        deployment_id=fields.get("deployment_id"),
        parameters=fields.get("parameters"),
        state=None if state is None else SimpleNamespace(type=SimpleNamespace(value=state.lower())),
    )


class _SyncClientContext:
    def __init__(self, client: object) -> None:
        self._client = client

    def __enter__(self) -> object:
        return self._client

    def __exit__(self, *_exc: object) -> bool:
        return False


@pytest.mark.asyncio
async def test_read_flow_run_returns_a_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    run_id, deployment_id = uuid.uuid4(), uuid.uuid4()
    client = SimpleNamespace(
        read_flow_run=AsyncMock(
            return_value=_run(
                run_id, "RUNNING", deployment_id=deployment_id, parameters={"project_id": "p"}
            )
        )
    )
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=client)
    context.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(flow_runs, "get_client", lambda: context)

    snapshot = await PrefectFlowRunClient().read_flow_run(run_id)

    assert snapshot.id == run_id
    assert snapshot.deployment_id == deployment_id
    assert snapshot.parameters == {"project_id": "p"}
    assert snapshot.state == "RUNNING"
    client.read_flow_run.assert_awaited_once_with(run_id)


@pytest.mark.asyncio
async def test_read_flow_run_without_state_or_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = uuid.uuid4()
    client = SimpleNamespace(read_flow_run=AsyncMock(return_value=_run(run_id, None)))
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=client)
    context.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(flow_runs, "get_client", lambda: context)

    snapshot = await PrefectFlowRunClient().read_flow_run(run_id)

    assert snapshot.state is None
    assert snapshot.parameters == {}


@pytest.mark.asyncio
async def test_request_cancellation_forces_cancelling(monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = uuid.uuid4()
    client = SimpleNamespace(set_flow_run_state=AsyncMock())
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=client)
    context.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(flow_runs, "get_client", lambda: context)
    monkeypatch.setattr(flow_runs, "Cancelling", lambda: _CANCELLING)

    await PrefectFlowRunClient().request_cancellation(run_id)

    kwargs = client.set_flow_run_state.await_args.kwargs
    assert kwargs["flow_run_id"] == run_id
    assert kwargs["force"] is True
    assert kwargs["state"] is _CANCELLING


def test_read_flow_run_states_reads_every_run_in_one_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running, unreported, stateless = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    client = MagicMock()
    client.read_flow_runs.return_value = [_run(running, "RUNNING"), _run(stateless, None)]
    opened: list[dict[str, Any]] = []

    def get_client(**kwargs: Any) -> _SyncClientContext:
        opened.append(kwargs)
        return _SyncClientContext(client)

    monkeypatch.setattr(flow_runs, "get_client", get_client)

    states = PrefectFlowRunClient().read_flow_run_states(
        [str(running), str(unreported), str(stateless)], timeout=2.5
    )

    assert states == {str(running): "RUNNING", str(stateless): None}
    assert opened == [{"sync_client": True, "httpx_settings": {"timeout": 2.5}}]
    client.read_flow_runs.assert_called_once()
    assert client.read_flow_runs.call_args.kwargs["limit"] == 3


def test_request_cancellation_blocking_uses_the_sync_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = uuid.uuid4()
    client = MagicMock()
    opened: list[dict[str, Any]] = []

    def get_client(**kwargs: Any) -> _SyncClientContext:
        opened.append(kwargs)
        return _SyncClientContext(client)

    monkeypatch.setattr(flow_runs, "get_client", get_client)
    monkeypatch.setattr(flow_runs, "Cancelling", lambda: _CANCELLING)

    PrefectFlowRunClient().request_cancellation_blocking(run_id, timeout=5.0)

    assert opened == [{"sync_client": True, "httpx_settings": {"timeout": 5.0}}]
    kwargs = client.set_flow_run_state.call_args.kwargs
    assert (kwargs["flow_run_id"], kwargs["force"]) == (run_id, True)
    assert kwargs["state"] is _CANCELLING


def test_read_flow_run_error_logs_reads_error_logs_newest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = uuid.uuid4()
    client = MagicMock()
    client.read_logs.return_value = [
        SimpleNamespace(message="Process exited with status code 1"),
        SimpleNamespace(message=""),
        SimpleNamespace(message="ImportError: boom"),
    ]
    opened: list[dict[str, Any]] = []

    def get_client(**kwargs: Any) -> _SyncClientContext:
        opened.append(kwargs)
        return _SyncClientContext(client)

    # Prefect is stubbed in tests, so the filter models just record their arguments.
    monkeypatch.setattr(flow_runs, "get_client", get_client)
    monkeypatch.setattr(flow_runs, "LogFilter", lambda **kwargs: kwargs)
    monkeypatch.setattr(flow_runs, "LogFilterFlowRunId", lambda **kwargs: kwargs)
    monkeypatch.setattr(flow_runs, "LogFilterLevel", lambda **kwargs: kwargs)
    monkeypatch.setattr(flow_runs, "LogSort", SimpleNamespace(TIMESTAMP_DESC="timestamp-desc"))

    messages = PrefectFlowRunClient().read_flow_run_error_logs(str(run_id), timeout=3.0, limit=5)

    assert messages == ["Process exited with status code 1", "ImportError: boom"]
    assert opened == [{"sync_client": True, "httpx_settings": {"timeout": 3.0}}]
    client.read_logs.assert_called_once_with(
        log_filter={"flow_run_id": {"any_": [run_id]}, "level": {"ge_": 40}},
        limit=5,
        sort="timestamp-desc",
    )
