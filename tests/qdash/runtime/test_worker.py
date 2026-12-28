"""``qdash worker start``: the options reach ``qdash.workflow.start_worker.main``."""

from __future__ import annotations

import pytest

from qdash.runtime import worker
from qdash.runtime.worker import WorkerOptions


@pytest.fixture
def received(monkeypatch: pytest.MonkeyPatch) -> list[list[str] | None]:
    calls: list[list[str] | None] = []
    monkeypatch.setattr("qdash.workflow.start_worker.main", calls.append)
    return calls


def test_defaults_defer_to_the_environment(received: list[list[str] | None]) -> None:
    worker.start_worker(WorkerOptions())
    assert received == [[]]


def test_options_are_forwarded(received: list[list[str] | None]) -> None:
    worker.start_worker(WorkerOptions(pool="lab-pool", role="backend", backend_only=True))
    assert received == [["--pool", "lab-pool", "--role", "backend", "--backend-only"]]


def test_a_blank_api_port_does_not_stop_the_worker(
    received: list[list[str] | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.config import Settings

    monkeypatch.setenv("API_PORT", "")
    worker.start_worker(WorkerOptions())
    assert received == [[]]
    assert Settings().api_port == 5715


def test_forwarded_options_parse_in_the_worker() -> None:
    from qdash.workflow import start_worker

    argv = worker.worker_argv(WorkerOptions(pool="lab-pool", role="default"))
    args = start_worker._parse_args(argv)
    assert (args.pool, args.role, args.backend_only) == ("lab-pool", "default", False)
