"""Centralized logging configuration for the QDash Workflow services.

Delegates to the shared YAML-based loader in :mod:`qdash.common.infrastructure.logging`.
"""

import os
from pathlib import Path

from qdash.common.infrastructure.logging import setup_logging as _setup
from qdash.plugin_sdk import run_logger

__all__ = ["run_logger", "setup_logging"]


def setup_logging(service_name: str = "workflow") -> None:
    """Configure application-wide logging from ``config/app/logging/workflow.yaml``.

    Logs go to ``QDASH_LOG_DIR`` when it is set, and to ``/app/logs`` otherwise.
    """
    configured = os.environ.get("QDASH_LOG_DIR", "").strip()
    log_dir = Path(configured).expanduser().resolve() if configured else Path("/app/logs")
    _setup("workflow", log_file=str(log_dir / f"{service_name}.log"))
