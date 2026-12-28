"""The ``qdash`` command with sleeping processes instead of MongoDB, Prefect, and the API.

Tests run it as the background process of ``--detach`` and ``qdash server exec``, so the
handshake, the signals, and the cleanup are the real ones. ``FAKE_QDASH`` selects a failure:
``crash`` ends a service during the start, ``hang`` never gets ready.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.cli import main as cli
from qdash.runtime.bootstrap import AdminCredentials, write_admin_credentials
from qdash.runtime.local import mongo, runner
from qdash.runtime.local.plan import Plan
from qdash.runtime.supervisor import ServiceSpec, Step

if TYPE_CHECKING:
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.local.ports import Ports

PASSWORD = "fake-Adm1n-pa55"  # noqa: S105 - a test value checked to stay hidden
MODE = os.environ.get("FAKE_QDASH", "")


def _prepare(
    _server: Any, _local: Any, layout: InstanceLayout, ports: Ports, *_args: Any, **_kwargs: Any
) -> Plan:
    layout.create()
    if not layout.admin_credentials_file.exists():
        write_admin_credentials(layout.admin_credentials_file, AdminCredentials("admin", PASSWORD))
    credentials = mongo.load_or_create_credentials(layout.credentials_file)
    return Plan(layout, ports, Path("/m/mongod"), "9.0.8", credentials, None)


def _build_steps(plan: Plan, _server: Any, _local: Any) -> list[Step]:
    crash = "print('no space left on device'); raise SystemExit(3)"
    sleep = "import time; print('service output', flush=True); time.sleep(60)"

    def service(name: str, log_name: str, port: int, code: str, *, ready: bool) -> ServiceSpec:
        return ServiceSpec(
            name=name,
            argv=[sys.executable, "-c", code],
            env=dict(os.environ),
            log_name=log_name,
            ready=lambda: ready,
            stop_timeout=5.0,
            address=f"http://127.0.0.1:{port}",
        )

    return [
        service("MongoDB", "mongod.log", plan.ports.mongo, sleep, ready=True),
        service(
            "QDash API/UI",
            "server.log",
            plan.ports.api,
            crash if MODE == "crash" else sleep,
            ready=not MODE,
        ),
    ]


if __name__ == "__main__":
    vars(runner).update(prepare=_prepare, build_steps=_build_steps)
    sys.exit(cli.main())
