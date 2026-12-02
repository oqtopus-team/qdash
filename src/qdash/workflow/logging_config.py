"""Centralized logging configuration for the QDash Workflow services.

Delegates to the shared YAML-based loader in :mod:`qdash.common.infrastructure.logging`.
"""

import logging

from prefect import get_run_logger
from prefect.exceptions import MissingContextError

from qdash.common.infrastructure.logging import setup_logging as _setup


def setup_logging(service_name: str = "workflow") -> None:
    """Configure application-wide logging from ``config/app/logging/workflow.yaml``."""
    _setup("workflow", log_file=f"/app/logs/{service_name}.log")


def run_logger(
    fallback: logging.Logger,
) -> logging.Logger | logging.LoggerAdapter[logging.Logger]:
    """Return the Prefect run logger, or ``fallback`` outside a flow or task run.

    Calibration messages must reach the Prefect UI. Module loggers do not, because
    the Prefect logging config only forwards ``prefect.*`` loggers to the API.
    """
    try:
        return get_run_logger()
    except MissingContextError:
        return fallback
