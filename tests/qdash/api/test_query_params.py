"""Pydantic query parameter models of the list routes."""

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from qdash.api.dependencies import (
    get_calibration_session_service,
    get_execution_service,
    get_execution_triage_service,
    get_forum_service,
    get_source_access_service,
    get_task_result_service,
)
from qdash.api.lib.auth import get_current_active_user
from qdash.api.lib.project import get_project_context
from qdash.api.schemas.forum import ForumPostFilterParams, ForumPostPaginationParams
from qdash.api.schemas.task_result import (
    TaskResultFilterParams,
    TaskResultPaginationParams,
)


class _Recorded(Exception):
    """Raised by the stand-in service once it has recorded the route's call."""


class _Recorder:
    """Stand-in service that records the first call and then stops the request."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def _call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            raise _Recorded

        return _call


@pytest.fixture
def app(test_client: TestClient) -> Iterator[FastAPI]:
    app = test_client.app
    assert isinstance(app, FastAPI)
    user = SimpleNamespace(username="alice")
    app.dependency_overrides[get_current_active_user] = lambda: user
    app.dependency_overrides[get_project_context] = lambda: SimpleNamespace(
        project_id="proj-1", user=user
    )
    yield app
    app.dependency_overrides.clear()


def _override(app: FastAPI, provider: Callable[..., Any]) -> _Recorder:
    recorder = _Recorder()
    app.dependency_overrides[provider] = lambda: recorder
    return recorder


def _call_route(client: TestClient, path: str, **kwargs: Any) -> None:
    with pytest.raises(_Recorded):
        client.get(path, **kwargs)


def test_task_result_models_default_and_bound_like_the_old_parameters() -> None:
    assert TaskResultPaginationParams().model_dump() == {
        "skip": 0,
        "limit": 50,
        "include_counts": True,
        "sort_order": "desc",
        "cursor": None,
    }
    assert all(value is None for value in TaskResultFilterParams().model_dump().values())
    assert TaskResultPaginationParams(limit=500).limit == 500
    with pytest.raises(ValidationError):
        TaskResultPaginationParams(limit=501)
    with pytest.raises(ValidationError):
        TaskResultPaginationParams(skip=-1)
    with pytest.raises(ValidationError):
        TaskResultPaginationParams.model_validate({"sort_order": "oldest"})


def test_forum_models_keep_the_open_status_default_and_patterns() -> None:
    assert ForumPostFilterParams().status == "open"
    assert ForumPostPaginationParams().model_dump() == {"skip": 0, "limit": 50}
    with pytest.raises(ValidationError):
        ForumPostFilterParams(target_type="chip")
    with pytest.raises(ValidationError):
        ForumPostPaginationParams(limit=201)


def test_task_result_list_combines_filter_and_pagination_params(
    app: FastAPI, test_client: TestClient
) -> None:
    service = _override(app, get_task_result_service)

    _call_route(
        test_client,
        "/task-results",
        params={
            "status": "failed",
            "step_id": "s1",
            "skip": 2,
            "limit": 5,
            "sort_order": "asc",
            "cursor": "abc",
            "unknown": "x",
        },
    )

    [(name, _, kwargs)] = service.calls
    assert name == "list_task_results"
    assert kwargs["project_id"] == "proj-1"
    assert kwargs["status"] == "failed"
    assert kwargs["step_id"] == "s1"
    assert kwargs["chip_id"] is None
    assert (kwargs["skip"], kwargs["limit"]) == (2, 5)
    assert kwargs["include_counts"] is True
    assert kwargs["sort_order"] == "asc"
    assert kwargs["cursor"] == "abc"


def test_task_result_list_answers_400_to_an_invalid_cursor(
    app: FastAPI, test_client: TestClient
) -> None:
    response = test_client.get("/task-results", params={"cursor": "not a cursor"})

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Invalid cursor"}


@pytest.mark.parametrize(
    ("path", "params", "field"),
    [
        ("/task-results", {"limit": 0}, "limit"),
        ("/task-results", {"skip": -1}, "skip"),
        ("/task-results", {"graph_node_id": ""}, "graph_node_id"),
        ("/task-results", {"graph_node_id": "CheckRabi"}, "graph_node_id"),
        ("/task-results", {"graph_node_id": '["call",null]'}, "graph_node_id"),
        ("/task-results", {"graph_node_id": '["call",1,"CheckRabi"]'}, "graph_node_id"),
        ("/task-results", {"graph_node_id": '["task","coarse","CheckRabi"]'}, "graph_node_id"),
        ("/task-results", {"graph_node_id": '["other",null,"CheckRabi"]'}, "graph_node_id"),
        ("/task-results", {"graph_node_id": r'["task",null,"\ud800"]'}, "graph_node_id"),
        ("/task-results", {"graph_node_id": "[" * 5000}, "graph_node_id"),
        ("/forum/posts", {"limit": 201}, "limit"),
        ("/forum/posts", {"status": "closed"}, "status"),
        ("/forum/posts", {"source": "human"}, "source"),
        ("/calibration-sessions", {"skip": 10_001}, "skip"),
        ("/executions", {"chip_id": "c", "date": "2026-01-01"}, "date"),
        ("/executions", {}, "chip_id"),
        ("/evaluations/executions", {"limit": 201}, "limit"),
        ("/agent/source/search", {"query": "x", "mode": "regex"}, "mode"),
    ],
)
def test_query_models_reject_out_of_bound_values(
    app: FastAPI, test_client: TestClient, path: str, params: dict[str, Any], field: str
) -> None:
    response = test_client.get(path, params=params)

    assert response.status_code == 422, response.text
    assert ["query", field] in [error["loc"] for error in response.json()["detail"]]


def test_forum_list_passes_defaults(app: FastAPI, test_client: TestClient) -> None:
    service = _override(app, get_forum_service)

    _call_route(test_client, "/forum/posts")

    [(_, _, kwargs)] = service.calls
    assert kwargs["status"] == "open"
    assert (kwargs["skip"], kwargs["limit"]) == (0, 50)


def test_calibration_session_list_reads_repeated_status_and_mine(
    app: FastAPI, test_client: TestClient
) -> None:
    service = _override(app, get_calibration_session_service)

    _call_route(
        test_client,
        "/calibration-sessions",
        params=[("status", "open"), ("status", "closed"), ("mine", "true")],
    )

    [(_, _, kwargs)] = service.calls
    assert [status.value for status in kwargs["statuses"]] == ["open", "closed"]
    assert kwargs["created_by"] == "alice"
    assert (kwargs["skip"], kwargs["limit"]) == (0, 20)


def test_execution_and_triage_lists_forward_their_params(
    app: FastAPI, test_client: TestClient
) -> None:
    executions = _override(app, get_execution_service)
    triages = _override(app, get_execution_triage_service)

    _call_route(
        test_client, "/executions", params={"chip_id": "c1", "date": "20260101", "limit": 7}
    )
    _call_route(test_client, "/evaluations/executions", params={"status": "completed", "skip": 3})

    [(name, _, list_call)] = executions.calls
    assert name == "list_executions"
    assert list_call["chip_id"] == "c1"
    assert list_call["date"] == "20260101"
    assert list_call["timezone"] == "UTC"
    assert list_call["limit"] == 7
    [(_, _, triage_kwargs)] = triages.calls
    assert triage_kwargs["triage_status"].value == "completed"
    assert triage_kwargs["skip"] == 3


def test_source_search_forwards_its_params(app: FastAPI, test_client: TestClient) -> None:
    service = _override(app, get_source_access_service)

    _call_route(
        test_client,
        "/agent/source/search",
        params={"query": "needle", "mode": "path", "case_sensitive": "true"},
    )

    [(_, args, kwargs)] = service.calls
    assert args == ("needle",)
    assert kwargs == {
        "root_name": None,
        "path_prefix": None,
        "mode": "path",
        "case_sensitive": True,
        "limit": 50,
    }
