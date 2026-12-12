"""Display labels of intervention reasons.

Keep in sync with ``REASON_LABELS`` in ``ui/src/features/agent-session/interventionLabels.ts``.
"""

from __future__ import annotations

from typing import Final

REASON_LABELS: Final[dict[str, str]] = {
    "unknown_outcome": "Unknown outcome",
    "recovery_exhausted": "Recovery exhausted",
    "evaluation_failed": "Evaluation failed",
    "platform_error": "Platform or hardware error",
    "policy_limit": "Session limit",
    "agent_request": "Agent request",
}


def reason_label(reason: str) -> str:
    """The display label of ``reason``, or ``reason`` itself when it has none."""
    return REASON_LABELS.get(reason, reason)
