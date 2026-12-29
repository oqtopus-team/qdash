"""Pass saved execution transitions to the MCP runtime without network I/O."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from qdash.plugin_sdk import ExecutionCompletedEvent, ExecutionStartedEvent, PluginEvent

logger = logging.getLogger(__name__)


def enqueue_execution(event: PluginEvent) -> None:
    """Publish a complete file atomically. A full or unavailable spool cannot stop a run."""
    if not isinstance(event, ExecutionStartedEvent | ExecutionCompletedEvent):
        return
    directory = os.environ.get("QDASH_MCP_EVENT_INBOX")
    if directory in (None, "") or event.project_id in (None, "") or not event.execution_id:
        return
    if isinstance(event, ExecutionStartedEvent):
        phase = "started"
    elif event.status in {"completed", "failed", "cancelled"}:
        phase = event.status
    else:
        return
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            # The shared inbox inherits its deployment group. Only that group can read.
            os.fchmod(stream.fileno(), 0o640)
            stream.write(
                json.dumps(
                    {
                        "name": f"execution.{phase}",
                        "project_id": event.project_id,
                        "execution_id": event.execution_id,
                        "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
                    }
                ).encode()
            )
        temporary.replace(Path(directory) / f"{uuid4().hex}.json")
    except (OSError, ValueError):
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
        logger.warning("Could not queue MCP execution event")
