"""Logging helpers for calibration tasks that run inside Prefect flows."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import logging


def run_logger(
    fallback: logging.Logger,
) -> logging.Logger | logging.LoggerAdapter[logging.Logger]:
    """Return the Prefect run logger, or ``fallback`` outside a flow or task run.

    Calibration messages must reach the Prefect UI. Module loggers do not, because
    the Prefect logging config only forwards ``prefect.*`` loggers to the API. Prefect is
    imported only here, so a plugin without Prefect installed gets ``fallback``.
    """
    try:
        from prefect import get_run_logger
        from prefect.exceptions import MissingContextError
    except ImportError:
        return fallback
    try:
        return get_run_logger()
    except MissingContextError:
        return fallback
