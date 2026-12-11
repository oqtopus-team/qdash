"""Container-side path constants shared between API and Workflow modules."""

from __future__ import annotations

from pathlib import Path

from qdash.plugin_sdk import CONTAINER_CONFIG_DIR

CONFIG_DIR: Path = CONTAINER_CONFIG_DIR
"""Base directory for configuration files grouped under app/, domain/, and agent/."""

CALIB_DATA_BASE: Path = Path("/app/calib_data")
"""Base directory for calibration data storage."""

WORKFLOW_DIR: Path = Path("/app/qdash/workflow")
"""Base directory for workflow module."""

CALIBTASKS_DIR: Path = WORKFLOW_DIR / "calibtasks"
"""Directory containing calibration task definitions."""

TEMPLATES_DIR: Path = WORKFLOW_DIR / "templates"
"""Directory for flow templates."""

SERVICE_DIR: Path = WORKFLOW_DIR / "service"
"""Directory for calibration service modules."""
