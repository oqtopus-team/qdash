"""Contracts for the agent tools a plugin offers through ``AgentToolSpec``.

QDash lists a plugin's agent tools at ``GET /plugins/agent-tools`` and runs one at
``POST /plugins/agent-tools/{plugin_id}/{tool_name}/invoke``; the ``pi-qdash`` agent calls
them through ``qdash_list_plugin_tools`` and ``qdash_invoke_plugin_tool``.

An ``AgentToolSpec`` target is one of:

- a callable taking ``(arguments, context)`` or ``(arguments)``;
- an :class:`AgentToolProtocol` object, whose ``run(arguments, context)`` QDash calls;
- a class building either, which receives the plugin's ``plugins.yaml`` config when its
  constructor takes a ``config`` parameter, as hook classes do.

``arguments`` is the JSON object the agent sent and ``context`` an :class:`AgentToolContext`
describing the caller. The result must be JSON-serializable. An object target may also carry
``input_schema`` (a JSON Schema object describing ``arguments``) and ``read_only``; the
spec's own ``input_schema`` wins, and a tool is read-only only when both say so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, TypeAlias, runtime_checkable

__all__ = [
    "AgentToolContext",
    "AgentToolFunction",
    "AgentToolHandler",
    "AgentToolProtocol",
]


@dataclass(frozen=True)
class AgentToolContext:
    """Who invokes an agent tool.

    Attributes:
        project_id: Project the request was made in, or ``None`` when the caller named none.
        username: Authenticated user invoking the tool.
    """

    project_id: str | None = None
    username: str | None = None


@runtime_checkable
class AgentToolProtocol(Protocol):
    """An object agent tool: QDash calls its ``run`` with the arguments and caller."""

    def run(self, arguments: Mapping[str, Any], context: AgentToolContext) -> object:
        """Run the tool and return a JSON-serializable result."""
        ...


AgentToolFunction: TypeAlias = (
    Callable[[Mapping[str, Any], AgentToolContext], object] | Callable[[Mapping[str, Any]], object]
)
"""A function agent tool, taking ``(arguments, context)`` or ``(arguments)``."""

AgentToolHandler: TypeAlias = AgentToolFunction | AgentToolProtocol
"""Any target an ``AgentToolSpec`` may name, once built."""
