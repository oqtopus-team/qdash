"""``qdash worker start``: set up and start the QDash Prefect worker.

The worker is :func:`qdash.workflow.start_worker.main`, the same entry point the workflow
image runs. It creates the work pool, registers the system flows with setup scripts it runs
from its own package directory, and then replaces this process with ``prefect worker start``,
so it works from any working directory once ``qdash`` is installed. The directory options
are exported first, as absolute paths, for the setup scripts and the worker to inherit.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from qdash.runtime.env_file import normalize_api_port


@dataclass(frozen=True)
class WorkerOptions:
    """How ``qdash worker start`` runs the worker; None defers to the environment."""

    pool: str | None = None
    role: str | None = None
    backend_only: bool = False


def worker_argv(options: WorkerOptions) -> list[str]:
    """The command line for :func:`qdash.workflow.start_worker.main`."""
    argv: list[str] = []
    if options.pool is not None:
        argv += ["--pool", options.pool]
    if options.role is not None:
        argv += ["--role", options.role]
    if options.backend_only:
        argv.append("--backend-only")
    return argv


def start_worker(options: WorkerOptions) -> None:
    """Run the worker setup, then become the Prefect worker; returns only on failure."""
    # The settings of the worker's processes reject the blank API_PORT the API takes as unset.
    normalize_api_port(os.environ)
    from qdash.workflow.start_worker import main

    main(worker_argv(options))
