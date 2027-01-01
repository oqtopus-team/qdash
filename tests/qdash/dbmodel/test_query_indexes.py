"""The compound indexes that back the hot read paths, as declared on their models."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pymongo import IndexModel

from qdash.dbmodel.calibration.agent_session import AgentActionDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.provenance.provenance import ParameterVersionDocument
from qdash.dbmodel.workspace.forum import ForumPostDocument
from qdash.dbmodel.workspace.mcp_usage import McpToolUsageBucketDocument
from qdash.dbmodel.workspace.plugin_hook_setting import PluginHookSettingDocument

if TYPE_CHECKING:
    from qdash.dbmodel.odm import Document


def _specs(model: type[Document]) -> dict[tuple[tuple[str, int], ...], dict[str, Any]]:
    specs: dict[tuple[tuple[str, int], ...], dict[str, Any]] = {}
    for index in model.Settings.indexes:
        document = dict(index.document if isinstance(index, IndexModel) else {"key": index})
        specs[tuple(document.pop("key").items())] = document
    return specs


@pytest.mark.parametrize(
    ("model", "key"),
    [
        (
            TaskResultHistoryDocument,
            (("project_id", 1), ("chip_id", 1), ("task_type", 1), ("status", 1), ("start_at", -1)),
        ),
        (TaskResultHistoryDocument, (("project_id", 1), ("execution_id", 1), ("start_at", 1))),
        (
            TaskResultHistoryDocument,
            (
                ("project_id", 1),
                ("execution_id", 1),
                ("invocation.step_id", 1),
                ("invocation.call_id", 1),
            ),
        ),
        (TaskResultHistoryDocument, (("project_id", 1), ("start_at", -1))),
        (ExecutionHistoryDocument, (("project_id", 1), ("start_at", -1))),
        (ParameterVersionDocument, (("project_id", 1), ("valid_from", -1))),
        (McpToolUsageBucketDocument, (("project_id", 1), ("bucket_start", 1))),
        (ParameterVersionDocument, (("project_id", 1), ("valid_until", 1), ("valid_from", -1))),
    ],
)
def test_query_index_is_declared(model: type[Document], key: tuple[tuple[str, int], ...]) -> None:
    assert key in _specs(model)


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (AgentActionDocument, "operation_id"),
        (AgentActionDocument, "execution_id"),
        (ExecutionHistoryDocument, "note.flow_run_id"),
    ],
)
def test_optional_lookup_keys_use_a_partial_string_index(model: type[Document], field: str) -> None:
    """A compound sparse index still holds every row with a project_id; a partial one does not."""
    spec = _specs(model)[(("project_id", 1), (field, 1))]

    assert spec["partialFilterExpression"] == {field: {"$type": "string"}}
    assert "sparse" not in spec


def test_agent_feedback_index_holds_feedback_threads_only() -> None:
    key = (("project_id", 1), ("agent_feedback.fingerprint", 1), ("status", 1), ("is_deleted", 1))
    spec = _specs(ForumPostDocument)[key]

    assert spec["partialFilterExpression"] == {"agent_feedback.fingerprint": {"$type": "string"}}


def test_one_unresolved_thread_per_agent_feedback_problem() -> None:
    key = (("project_id", 1), ("agent_feedback_key", 1))
    spec = _specs(ForumPostDocument)[key]
    assert spec["unique"] is True
    assert spec["partialFilterExpression"] == {"agent_feedback_key": {"$type": "string"}}


def test_one_mcp_usage_bucket_per_key_kept_for_ninety_days() -> None:
    specs = _specs(McpToolUsageBucketDocument)
    fields = ("project_id", "bucket_start", "tool", "source", "mcp_version", "client_name")

    assert specs[tuple((field, 1) for field in fields)]["unique"] is True
    assert specs[(("bucket_start", 1),)]["expireAfterSeconds"] == 7_776_000


def test_one_setting_per_plugin_hook() -> None:
    spec = _specs(PluginHookSettingDocument)[(("plugin_id", 1), ("hook_name", 1))]

    assert spec["unique"] is True


def test_stale_metric_index_without_project_is_gone() -> None:
    keys = _specs(TaskResultHistoryDocument)
    assert all(key[0][0] == "project_id" or key == (("entity_id", 1),) for key in keys)


@pytest.mark.parametrize(
    "model", [QubitDocument, CouplingDocument, ExecutionHistoryDocument], ids=lambda m: m.__name__
)
def test_project_chip_prefix_index_is_not_declared_twice(model: type[Document]) -> None:
    assert (("project_id", 1), ("chip_id", 1)) not in _specs(model)
