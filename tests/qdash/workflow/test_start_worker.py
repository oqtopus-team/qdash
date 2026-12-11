"""The worker entrypoint runs its setup scripts, then becomes the Prefect worker."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow import start_worker

if TYPE_CHECKING:
    import pytest


def test_the_entrypoint_replaces_itself_with_the_prefect_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    calls: list[tuple[str, object]] = []
    # main() sets this with setdefault; monkeypatch restores it afterwards.
    monkeypatch.setenv("PREFECT_LOGGING_SETTINGS_PATH", "/unused")
    monkeypatch.setattr(start_worker, "setup_logging", lambda service_name: None)
    monkeypatch.setattr(start_worker, "Path", lambda value: tmp_path / str(value).lstrip("/"))
    monkeypatch.setattr(
        start_worker.subprocess, "run", lambda argv, check: calls.append(("run", argv[-1]))
    )
    monkeypatch.setattr(
        start_worker.os, "execvp", lambda file, argv: calls.append(("exec", (file, argv)))
    )

    start_worker.main()

    assert calls == [
        ("run", "setup_work_pool.py"),
        ("run", "register_system_flows.py"),
        ("run", "relocate_user_flow_deployments.py"),
        ("run", "setup_automations.py"),
        ("exec", ("prefect", ["prefect", "worker", "start", "--pool", "user-flows-pool"])),
    ]
