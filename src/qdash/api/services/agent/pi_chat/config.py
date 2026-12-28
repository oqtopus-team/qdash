"""Where the Pi Agent Runtime is, how long to wait for it, and the credentials sent to it."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.agent.config import AgentConfig

DEFAULT_RUNTIME_URL = "http://agent-runtime:8002"


def resolve_runtime_url(environ: Mapping[str, str] | None = None) -> str:
    """``PI_AGENT_RUNTIME_URL`` without a trailing ``/``, so ``f"{url}/chat"`` has one slash.

    A blank value counts as unset, as in ``qdash.common.capabilities``.
    """
    env = os.environ if environ is None else environ
    return (env.get("PI_AGENT_RUNTIME_URL", "").strip() or DEFAULT_RUNTIME_URL).rstrip("/")


RUNTIME_URL = resolve_runtime_url()

# No read timeout: a turn runs until it answers or the user stops it, and a
# tool waiting on a calibration can be quiet for a long time. The runtime pings
# every few seconds (translated to SSE comments), so a dead runtime still
# surfaces as a closed stream rather than a hang.
REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)
# A fork call; the pending branch's lease (BRANCH_LEASE) outlasts it.
FORK_TIMEOUT = 60.0

# Maps QDash's reasoning_effort vocabulary onto Pi thinking levels.
_THINKING_LEVELS = {
    "none": "off",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
}


def thinking_level(config: AgentConfig) -> str | None:
    """Map the configured model's reasoning effort onto a Pi thinking level."""
    effort = config.model.reasoning_effort
    return _THINKING_LEVELS.get(effort.lower()) if effort is not None else None


@dataclass(frozen=True)
class QDashAuth:
    """User credentials forwarded only in internal headers, never chat payloads."""

    access_token: str = field(repr=False)
    project_id: str | None = None

    def headers(self) -> dict[str, str]:
        if not self.access_token:
            raise RuntimeError("QDash user token is required")
        headers = {"X-QDash-Token": self.access_token}
        if self.project_id is not None and self.project_id != "":
            headers["X-QDash-Project-Id"] = self.project_id
        return headers


def runtime_headers() -> dict[str, str]:
    """Return the internal runtime credential, failing closed when it is absent.

    A blank ``AGENT_RUNTIME_TOKEN`` counts as unset, as in ``qdash.common.capabilities``.
    """
    token = os.environ.get("AGENT_RUNTIME_TOKEN", "")
    if not token.strip():
        token = ""
    if not token and (token_file := os.environ.get("AGENT_RUNTIME_TOKEN_FILE", "").strip()):
        token = Path(token_file).expanduser().read_text().strip()
    if not token:
        msg = "Pi Agent Runtime credential is unavailable"
        raise RuntimeError(msg)
    return {"Authorization": f"Bearer {token}"}
