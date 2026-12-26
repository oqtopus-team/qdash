"""Development reload targets for the local API and the supervised Prefect worker."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

PACKAGE = Path(__file__).resolve().parents[1]
POLL_INTERVAL = 1.0
YAML_PATTERNS = ("*.yaml", "*.yml")


def config_dirs(env: Mapping[str, str], *, worker: bool = False) -> list[Path]:
    """Use the same layers as the services, excluding mutable hardware data."""
    from qdash.common.config.paths import resolve_config_dir, resolve_config_override_dir

    base = resolve_config_dir(env)
    override = resolve_config_override_dir(base, env)
    layers = ("app", "domain") if worker else ("app", "domain", "agent")
    roots = [base / name for name in layers]
    if override is not None:
        if worker:
            roots.extend(override / name for name in layers)
        else:
            # Watch the root so creating the first override subdirectory is visible.
            roots.append(override)
    return roots


def _worker_files(directories: list[Path]) -> Iterator[Path]:
    # Flow and task implementations already load in a fresh process on every run.
    workflow = PACKAGE / "workflow"
    yield PACKAGE / "runtime" / "worker.py"
    yield PACKAGE / "config.py"
    yield from (PACKAGE / "common" / "config").rglob("*.py")
    yield from workflow.glob("*.py")
    for directory in directories:
        for pattern in YAML_PATTERNS:
            yield from directory.rglob(pattern)


def _snapshot(directories: list[Path]) -> dict[Path, tuple[int, int]]:
    files = {}
    for path in _worker_files(directories):
        if path.name.startswith("."):
            continue
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        files[path] = (stat.st_mtime_ns, stat.st_size)
    return files


def _idle(api_url: str, csrf_client: str | None) -> bool:
    """Don't interrupt a flow, including while it starts or cancels."""
    import httpx

    states = ["PENDING", "RUNNING", "PAUSED", "CANCELLING"]
    try:
        with httpx.Client(base_url=api_url, timeout=1.0, trust_env=False) as client:
            if csrf_client is not None:
                token = client.get("csrf-token", params={"client": csrf_client})
                token.raise_for_status()
                payload = token.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("token"), str):
                    return False
                client.headers["Prefect-Csrf-Client"] = csrf_client
                client.headers["Prefect-Csrf-Token"] = payload["token"]
            response = client.post(
                "flow_runs/count", json={"flow_runs": {"state": {"type": {"any_": states}}}}
            )
            response.raise_for_status()
            count = response.json()
    except (httpx.HTTPError, ValueError):
        return False
    return type(count) is int and count == 0


class WorkerReload:
    """Coalesce edits until one quiet interval and an idle local Prefect server."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.api_url = env["PREFECT_API_URL"]
        self.csrf_client = (
            str(uuid.uuid4())
            if env.get("PREFECT_SERVER_API_CSRF_PROTECTION_ENABLED") == "true"
            else None
        )
        self.directories = config_dirs(env, worker=True)
        self.previous = _snapshot(self.directories)
        self.pending = False
        self.next_check = 0.0

    def __call__(self, notify: Callable[[str], None]) -> bool:
        now = time.monotonic()
        if now < self.next_check:
            return False
        self.next_check = now + POLL_INTERVAL
        try:
            current = _snapshot(self.directories)
        except OSError as exc:
            notify(f"Worker reload deferred: {exc}")
            return False
        if current != self.previous:
            self.previous = current
            if not self.pending:
                notify("Worker changes detected. Waiting for Prefect to be idle")
            self.pending = True
            return False
        if not self.pending or not _idle(self.api_url, self.csrf_client):
            return False
        self.pending = False
        return True
