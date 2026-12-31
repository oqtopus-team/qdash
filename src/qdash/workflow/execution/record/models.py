"""Pydantic models for execution state.

This module defines structured models for execution metadata,
replacing untyped dict[str, Any] with proper type annotations.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final, Self

from pydantic import BaseModel, Field

from qdash.plugin_sdk import ParameterModel

GitHubPushResults = dict[str, Any]
"""Pushed file type to commit SHA, status message, or ``{"commit"|"error": ...}`` dict.

Kept as a plain dict so the service layer can store its ``GitHubPushResultsDict``
TypedDict without a conversion contract.
"""

KNOWN_NOTE_FIELDS = frozenset({"stage_results", "github_push_results", "config_commit_id"})


# Keys every serialized ``ParameterModel`` carries next to its ``value``; a custom
# mapping a task returns as an output lacks them and is stored as it is.
_SERIALIZED_PARAMETER_KEYS: Final = frozenset({"value", "value_type", "unit"})


def _parameter_value(parameter: Any) -> Any:
    """The value of an output parameter, serialized or in memory; anything else as is."""
    if isinstance(parameter, ParameterModel):
        return parameter.value
    if isinstance(parameter, Mapping) and parameter.keys() >= _SERIALIZED_PARAMETER_KEYS:
        return parameter["value"]
    return parameter


def persisted_stage_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """``result`` with each output parameter of every ``calls`` entry reduced to its value.

    Only parameter models, in memory or serialized, are reduced; any other output
    value, such as a custom mapping, is stored as it is.

    A step stores the results of all its targets in one execution document, which
    MongoDB caps at 16 MiB. Every successful call carries its full output
    parameter models (unit, description, provenance, ...), which a 1,024-qubit
    step with dozens of calls per qubit pushes past that cap. The execution keeps
    each output's value next to the call's ``task_id``; the full parameters stay
    in that task's result history. ``result`` itself is not changed, so the
    running workflow keeps the full outputs.
    """
    return {key: _persisted_value(key, value) for key, value in result.items()}


def _persisted_value(key: str, value: Any) -> Any:
    if isinstance(value, Mapping):
        return persisted_stage_result(value)
    if key == "calls" and isinstance(value, list):
        return [_persisted_call(call) for call in value]
    return value


def _persisted_call(call: Any) -> Any:
    if not isinstance(call, Mapping):
        return call
    persisted = dict(call)
    output = persisted.get("output")
    if isinstance(output, Mapping):
        persisted["output"] = {name: _parameter_value(item) for name, item in output.items()}
    return persisted


class StageResult(BaseModel):
    """Result of a calibration stage execution."""

    result: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """Create from a persisted stage entry.

        Legacy entries may omit ``timestamp`` or store an empty string; both load
        as ``None`` instead of failing datetime validation.
        """
        return cls(result=data.get("result", {}), timestamp=data.get("timestamp") or None)

    def to_dict(self) -> dict[str, Any]:
        """Convert to the persisted stage entry format, outputs reduced to their values.

        The stage keeps its full result in memory for the running workflow; only
        the persisted copy is reduced (see :func:`persisted_stage_result`).
        """
        return {"result": persisted_stage_result(self.result), "timestamp": self.timestamp}


class ExecutionNote(BaseModel):
    """Structured note for execution metadata.

    This replaces the untyped dict[str, Any] note with a proper model.
    All fields are optional for backwards compatibility.

    Attributes:
        stage_results: Results from each calibration stage
        github_push_results: Results from GitHub push operations
        config_commit_id: Git commit ID of the config used
        extra: Additional unstructured data for extensibility
    """

    stage_results: dict[str, StageResult] = Field(default_factory=dict)
    github_push_results: GitHubPushResults = Field(default_factory=dict)
    config_commit_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    def record_stage(self, stage_name: str, result: dict[str, Any], timestamp: datetime) -> None:
        """Record a stage result; its persisted copy keeps only output parameter values.

        Args:
            stage_name: Name of the stage
            result: Stage result data
            timestamp: Timestamp when the stage was recorded
        """
        self.stage_results[stage_name] = StageResult(result=result, timestamp=timestamp)

    def get_stage(self, stage_name: str) -> StageResult | None:
        """Get a stage result.

        Args:
            stage_name: Name of the stage

        Returns:
            Stage result or None if not found
        """
        return self.stage_results.get(stage_name)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for persistence.

        Returns:
            Dictionary representation compatible with legacy format
        """
        data: dict[str, Any] = {}

        if self.stage_results:
            data["stage_results"] = {
                name: stage.to_dict() for name, stage in self.stage_results.items()
            }

        if self.github_push_results:
            data["github_push_results"] = self.github_push_results

        if self.config_commit_id is not None and self.config_commit_id != "":
            data["config_commit_id"] = self.config_commit_id

        # Merge extra fields
        data.update(self.extra)

        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Self:
        """Create from dictionary (legacy format).

        Args:
            data: Dictionary data (may be None or legacy format)

        Returns:
            ExecutionNote instance
        """
        if data is None or len(data) == 0:
            return cls()

        raw_stages = data.get("stage_results", {})
        stage_results = {
            name: StageResult.from_dict(stage_data)
            for name, stage_data in raw_stages.items()
            if isinstance(stage_data, dict)
        }

        return cls(
            stage_results=stage_results,
            github_push_results=data.get("github_push_results", {}),
            config_commit_id=data.get("config_commit_id"),
            extra={k: v for k, v in data.items() if k not in KNOWN_NOTE_FIELDS},
        )
