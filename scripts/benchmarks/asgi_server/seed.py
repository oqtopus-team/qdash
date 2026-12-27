#!/usr/bin/env python3
"""Seed a disposable MongoDB and calibration directory for the ASGI server benchmark.

``run_benchmark.py`` starts a ``mongod`` with :func:`disposable_mongod`, applies the QDash
migrations, and runs this file as a child process in the environment the servers get::

    python scripts/benchmarks/asgi_server/seed.py --manifest /tmp/x/manifest.json

The manifest names the requests of every workload and holds the generated access token, so it
is written with mode 0600 and belongs in the temporary directory. ``--check`` does all of this
on its own temporary instance, prints the counts, and deletes everything.

Everything seeded is synthetic, and the content is the same for the same ``--seed`` except for
identifiers and credentials QDash generates. Seeding refuses a database that is not on
loopback or not named ``qdash_bench_*`` before it connects, and one that already has users.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping

    from qdash.runtime.local.mongo import MongoCredentials

DB_PREFIX = "qdash_bench_"
DB_NAME = f"{DB_PREFIX}asgi"
CHIP_ID = "bench-64q"
CHIP_SIZE = 64
TOPOLOGY_ID = "square-lattice-mux-64"
USERNAME = "bench-admin"
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
"""A fixed start, so two runs seed the same history whatever the date."""
SEED_TIMEOUT = 600
HEALTH_PATH = "/api/health"
"""Left out of the OpenAPI document, so it is the one path not looked up there."""
TASKS: tuple[tuple[str, str, str, float], ...] = (
    ("CheckQubitFrequency", "qubit_frequency", "GHz", 4.8),
    ("CheckRabi", "rabi_frequency", "MHz", 12.0),
    ("CheckT1", "t1", "us", 45.0),
    ("CheckT2Echo", "t2_echo", "us", 60.0),
    ("CheckRamsey", "t2_star", "us", 22.0),
    ("ReadoutClassification", "average_readout_fidelity", "", 0.97),
    ("RandomizedBenchmarking", "average_gate_fidelity", "", 0.998),
    ("CreateDRAGPIPulse", "drag_pi_amplitude", "", 0.4),
)
"""Task name, output parameter, unit, and typical value."""


class BenchmarkSetupError(RuntimeError):
    """The benchmark cannot run on this machine or against this database."""


@dataclass(frozen=True)
class SeedSpec:
    """How much is seeded."""

    task_results: int = 20_000
    executions: int = 400
    artifacts: int = 32
    seed: int = 1


@dataclass(frozen=True)
class MongoInstance:
    """A running disposable ``mongod``."""

    port: int
    pid: int
    version: str
    credentials: MongoCredentials


def find_binary(name: str, variable: str) -> Path:
    """``$variable``, else the newest one ``qdash server start`` downloaded, else ``PATH``."""
    configured = os.environ.get(variable, "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not (path.is_file() and os.access(path, os.X_OK)):
            raise BenchmarkSetupError(f"{variable}={configured} is not an executable file")
        return path
    cache = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "qdash" / name
    versions = sorted(
        (path for path in cache.glob("*") if re.fullmatch(r"\d+(\.\d+)*", path.name)),
        key=lambda path: tuple(int(part) for part in path.name.split(".")),
        reverse=True,
    )
    for version in versions:
        for path in sorted(version.rglob(name)):
            if path.is_file() and os.access(path, os.X_OK):
                return path
    found = shutil.which(name)
    if found is None:
        raise BenchmarkSetupError(
            f"no {name}: set {variable}, put it on PATH, or run `qdash server start` once"
        )
    return Path(found)


@contextmanager
def disposable_mongod(directory: Path) -> Generator[MongoInstance, None, None]:
    """Run a ``mongod`` with access control on loopback until the block exits."""
    from qdash.runtime.binaries.mongod import DATA_MARKER_NAME, format_version, mongod_version
    from qdash.runtime.local.mongo import (
        MongoCredentials,
        bootstrap_auth,
        mongo_ping,
        mongod_argv,
    )
    from qdash.runtime.processes import free_port, terminate

    mongod = find_binary("mongod", "MONGOD_BIN")
    version = format_version(mongod_version(mongod))
    dbpath = directory / "mongo" / "db"
    dbpath.mkdir(parents=True)
    port = free_port()
    credentials = MongoCredentials("qdash-bench", secrets.token_urlsafe(24))
    log = directory / "mongod.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - the resolved mongod
            # A fixed cache keeps results from depending on the memory of the machine.
            [*mongod_argv(mongod, dbpath, port), "--wiredTigerCacheSizeGB", "1"],
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        wait_until(lambda: mongo_ping(port), process, log, 60)
        bootstrap_auth(port, credentials, dbpath.parent / DATA_MARKER_NAME, version)
        yield MongoInstance(port, process.pid, version, credentials)
    finally:
        terminate(process.pid, 30, popen=process)


def service_environment(directory: Path, mongo: MongoInstance) -> dict[str, str]:
    """The whole environment of the migrations, the seeding, and the servers.

    Only what the operating system needs is inherited, so no setting, credential, or ``.env``
    of the user reaches them.
    """
    from qdash.runtime.child_env import os_env

    home = directory / "home"
    for path in (home, directory / "calib", directory / "logs", directory / "config.d"):
        path.mkdir(exist_ok=True)
    return os_env(os.environ) | {
        "HOME": str(home),
        "ENV": "benchmark",
        "QDASH_HOME": str(home),
        "QDASH_LOG_DIR": str(directory / "logs"),
        "QDASH_CONFIG_OVERRIDE_DIR": str(directory / "config.d"),
        "CALIB_DATA_PATH": str(directory / "calib"),
        "MONGO_HOST": "127.0.0.1",
        "MONGO_PORT": str(mongo.port),
        "MONGO_DB_NAME": DB_NAME,
        "MONGO_INITDB_ROOT_USERNAME": mongo.credentials.username,
        "MONGO_INITDB_ROOT_PASSWORD": mongo.credentials.password,
        # Nothing listens there; no workload calls Prefect.
        "PREFECT_API_URL": "http://127.0.0.1:9/api",
        "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
    }


def wait_until(
    ready: Callable[[], bool], process: subprocess.Popen[bytes], log: Path, timeout: float
) -> None:
    """Wait for ``ready``; report the end of the log when the process exits or takes too long."""
    deadline = time.monotonic() + timeout
    while not ready():
        if process.poll() is not None or time.monotonic() > deadline:
            tail = log.read_text(encoding="utf-8", errors="replace")[-3000:]
            raise BenchmarkSetupError(f"a server did not start; the end of {log.name}:\n{tail}")
        time.sleep(0.05)


def run_step(argv: list[str], env: Mapping[str, str], what: str) -> None:
    result = subprocess.run(  # noqa: S603 - this interpreter and the repository's own modules
        [sys.executable, *argv],
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=SEED_TIMEOUT,
        check=False,
    )
    if result.returncode != 0:
        raise BenchmarkSetupError(f"{what} failed:\n{result.stdout}\n{result.stderr}")


def prepare_database(directory: Path, env: Mapping[str, str], spec: SeedSpec) -> dict[str, Any]:
    """Apply the migrations once, seed the database, and return the manifest."""
    manifest = directory / "manifest.json"
    run_step(["-m", "qdash.dbmodel.migration", "run", "--execute"], env, "the migrations")
    arguments = [f"--{name.replace('_', '-')}={value}" for name, value in asdict(spec).items()]
    run_step([str(Path(__file__).resolve()), f"--manifest={manifest}", *arguments], env, "seeding")
    loaded: dict[str, Any] = json.loads(manifest.read_text(encoding="utf-8"))
    return loaded


def synthetic_png(rng: random.Random, width: int = 320, height: int = 240) -> bytes:
    """A valid grayscale PNG of noise, which does not compress, like a dense heatmap."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\0" + rng.randbytes(width) for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 1))
        + chunk(b"IEND", b"")
    )


def synthetic_figure_json(rng: random.Random, points: int = 1500) -> bytes:
    """A Plotly figure of a noisy oscillation, about 40 KB."""
    x = [round(i * 0.01, 4) for i in range(points)]
    y = [math.cos(6.0 * value) + rng.gauss(0, 0.05) for value in x]
    trace = {"type": "scatter", "mode": "markers", "x": x, "y": y}
    return json.dumps({"data": [trace], "layout": {"title": "synthetic"}}).encode()


def _parameter(name: str, value: float, unit: str, at: datetime, ids: tuple[str, str]) -> Any:
    return {
        "parameter_name": name,
        "value": value,
        "value_type": "float",
        "error": abs(value) * 0.01,
        "unit": unit,
        "description": f"Synthetic {name}",
        "calibrated_at": at,
        "execution_id": ids[0],
        "task_id": ids[1],
    }


def _insert(documents: Iterable[Any], batch: int = 2000) -> int:
    """Insert validated documents as the ODM encodes them, many at a time."""
    from qdash.dbmodel.odm import encode_bson

    count = 0
    pending: list[dict[str, Any]] = []
    collection = None
    for document in documents:
        collection = type(document).get_collection()
        row = encode_bson(document)
        if row.get("_id") is None:
            row.pop("_id", None)
        pending.append(row)
        count += 1
        if len(pending) >= batch:
            collection.insert_many(pending)
            pending = []
    if collection is not None and pending:
        collection.insert_many(pending)
    return count


def _require_benchmark_target() -> None:
    """Refuse any other database before connecting: ``init_db`` already changes its indexes."""
    host, name = os.environ.get("MONGO_HOST", ""), os.environ.get("MONGO_DB_NAME", "")
    if host != "127.0.0.1" or not name.startswith(DB_PREFIX):
        raise BenchmarkSetupError(f"refusing to seed {name!r} on {host!r}; use run_benchmark.py")


def _require_no_users() -> None:
    from qdash.repository.user import MongoUserRepository

    if MongoUserRepository().count() > 0:
        raise BenchmarkSetupError("refusing to seed a database that already has users")


def seed_database(spec: SeedSpec) -> dict[str, Any]:
    """Fill the database the environment names and return the manifest."""
    _require_benchmark_target()
    from qdash.api.db.session import init_db
    from qdash.api.services.admin_bootstrap import create_admin_with_project
    from qdash.common.config.path_resolver import (
        execution_calib_data_dir,
        to_portable_calib_data_path,
    )
    from qdash.common.config.topology import load_topology
    from qdash.datamodel.system_info import SystemInfoModel
    from qdash.dbmodel.chip import ChipDocument
    from qdash.dbmodel.coupling import CouplingDocument
    from qdash.dbmodel.execution_history import ExecutionHistoryDocument
    from qdash.dbmodel.qubit import QubitDocument
    from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

    init_db()
    _require_no_users()
    rng = random.Random(spec.seed)  # noqa: S311 - reproducible test data
    created = create_admin_with_project(
        USERNAME,
        secrets.token_urlsafe(24),
        display_name="Benchmark",
        project_name="ASGI server benchmark",
    )
    if created.user is None or created.project is None:
        raise BenchmarkSetupError("the benchmark user could not be created")
    owner: dict[str, Any] = {
        "project_id": created.project.project_id,
        "user_id": created.user.user_id,
        "username": USERNAME,
        "chip_id": CHIP_ID,
    }
    system_info = SystemInfoModel(created_at=EPOCH, updated_at=EPOCH)
    execution_ids = [
        f"{(EPOCH + timedelta(days=index // 20)):%Y%m%d}-{index % 20:03d}"
        for index in range(spec.executions)
    ]

    figures: list[str] = []
    json_figures: list[str] = []
    for index in range(spec.artifacts):
        directory = execution_calib_data_dir(USERNAME, execution_ids[index % spec.executions])
        (directory / "fig").mkdir(parents=True, exist_ok=True)
        for suffix, content, paths in (
            ("png", synthetic_png(rng), figures),
            ("json", synthetic_figure_json(rng), json_figures),
        ):
            path = directory / "fig" / f"{TASKS[index % len(TASKS)][0]}_{index:03d}.{suffix}"
            path.write_bytes(content)
            paths.append(to_portable_calib_data_path(path))

    def values(qid: str) -> dict[str, Any]:
        ids = (execution_ids[-1], f"seed-{qid}")
        return {
            name: _parameter(name, typical * rng.uniform(0.9, 1.02), unit, EPOCH, ids)
            for _task, name, unit, typical in TASKS
        }

    topology = load_topology(TOPOLOGY_ID)
    _insert(
        [
            ChipDocument(
                **owner,
                size=CHIP_SIZE,
                topology_id=TOPOLOGY_ID,
                installed_at=EPOCH,
                system_info=system_info,
            )
        ]
    )
    counts = {"chips": 1}
    counts["qubits"] = _insert(
        QubitDocument(**owner, qid=str(qid), data=values(str(qid)), system_info=system_info)
        for qid in sorted(topology.qubits)
    )
    counts["couplings"] = _insert(
        CouplingDocument(
            **owner,
            qid=f"{control}-{target}",
            data={
                "zx90_gate_fidelity": _parameter(
                    "zx90_gate_fidelity", rng.uniform(0.95, 0.995), "", EPOCH, ("seed", "seed")
                )
            },
            system_info=system_info,
        )
        for control, target in topology.couplings
    )
    counts["executions"] = _insert(
        ExecutionHistoryDocument(
            **owner,
            name="Synthetic calibration",
            execution_id=execution_id,
            calib_data_path=execution_id.replace("-", "/"),
            note={"stage": index % 4},
            status="failed" if index % 17 == 0 else "completed",
            tags=["benchmark", f"batch-{index % 5}"],
            start_at=EPOCH + timedelta(hours=index),
            end_at=EPOCH + timedelta(hours=index, minutes=40),
            elapsed_time=2400.0,
            message="",
            system_info=system_info,
        )
        for index, execution_id in enumerate(execution_ids)
    )

    def task_result(index: int) -> TaskResultHistoryDocument:
        name, output, unit, typical = TASKS[index % len(TASKS)]
        # Every task visits every qubit in turn, so each has a latest result.
        qid = str((index // len(TASKS)) % CHIP_SIZE)
        run = index * spec.executions // spec.task_results
        execution_id = execution_ids[run]
        task_id = f"{rng.getrandbits(128):032x}"
        failed = rng.random() < 0.05
        start = EPOCH + timedelta(hours=run, seconds=30 * (index % 80))
        figure = index % spec.artifacts
        return TaskResultHistoryDocument(
            **owner,
            task_id=task_id,
            name=name,
            upstream_id="",
            status="failed" if failed else "completed",
            message="Synthetic fit did not converge" if failed else "",
            input_parameters={
                "qubit_frequency": _parameter(
                    "qubit_frequency", rng.uniform(4, 5), "GHz", start, (execution_id, task_id)
                ),
                "readout_amplitude": _parameter(
                    "readout_amplitude", rng.uniform(0.01, 0.1), "", start, (execution_id, task_id)
                ),
            },
            output_parameters={}
            if failed
            else {
                output: _parameter(
                    output,
                    typical * rng.uniform(0.9, 1.02),
                    unit,
                    start,
                    (execution_id, task_id),
                )
            },
            output_parameter_names=[output],
            run_parameters={
                "shots": {"value": 1024, "value_type": "int"},
                "interval": {"value": 150_000, "value_type": "int", "unit": "ns"},
            },
            quality_metrics={} if failed else {"r2": rng.uniform(0.9, 1)},
            note={},
            figure_path=[figures[figure]],
            json_figure_path=[json_figures[figure]],
            start_at=start,
            end_at=start + timedelta(seconds=25),
            elapsed_time=25.0,
            task_type="qubit",
            system_info=system_info,
            qid=qid,
            execution_id=execution_id,
            tags=["benchmark"],
        )

    counts["task_results"] = _insert(task_result(index) for index in range(spec.task_results))
    counts["artifact_files"] = len(figures) + len(json_figures)
    return {
        "headers": {
            "Authorization": f"Bearer {created.user.access_token}",
            "X-Project-Id": created.project.project_id,
        },
        "counts": counts,
        "spec": asdict(spec),
        "workloads": workloads(spec, execution_ids, figures, json_figures),
    }


def api_paths() -> dict[str, str]:
    """The served path of each GET operation, read from the application's own OpenAPI document."""
    from qdash.api.app import create_app

    app = create_app()
    return {
        operation["operationId"]: app.root_path + path
        for path, item in app.openapi()["paths"].items()
        for method, operation in item.items()
        if method == "get"
    }


def workloads(
    spec: SeedSpec, execution_ids: list[str], figures: list[str], json_figures: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """The requests of each workload, as ``{"name", "path", "weight"}``."""
    paths = api_paths()

    def get(
        operation: str,
        weight: float = 1,
        *,
        path: dict[str, str] | None = None,
        file: str | None = None,
        **query: Any,
    ) -> dict[str, Any]:
        if operation not in paths:
            raise BenchmarkSetupError(f"the API has no GET operation {operation!r} any more")
        target = paths[operation].format(**{k: quote(v, safe="") for k, v in (path or {}).items()})
        if file is not None:
            query["path"] = file
        if query:
            target += "?" + urlencode(query)
        return {"name": operation, "path": target, "weight": weight}

    chip = {"chip_id": CHIP_ID}
    last = spec.task_results
    recent = execution_ids[-8:]
    loads = {
        "health": [{"name": "health", "path": HEALTH_PATH, "weight": 1}],
        "chips": [
            get("listChips"),
            get("getChip", path=chip),
            get("listChipQubits", path=chip, limit=CHIP_SIZE),
        ],
        "task_results": [
            get("listTaskResults", 2, chip_id=CHIP_ID, limit=50),
            get("listTaskResults", chip_id=CHIP_ID, limit=100, skip=last // 2),
            get("listTaskResults", chip_id=CHIP_ID, limit=50, qid="7", task_name=TASKS[2][0]),
            *(
                get("getLatestQubitTaskResults", chip_id=CHIP_ID, task=task[0])
                for task in TASKS[:3]
            ),
        ],
        "execution": [
            get("listExecutions", 4, chip_id=CHIP_ID, limit=20),
            get("listExecutions", 1, chip_id=CHIP_ID, limit=20, skip=spec.executions // 2),
            *(get("getExecution", 5 / len(recent), path={"execution_id": one}) for one in recent),
        ],
        "artifact": [
            *(get("getFigureByPath", file=one) for one in figures),
            *(get("downloadArtifactByPath", file=one) for one in json_figures),
        ],
    }
    # A browsing session: mostly lists, then details, then the figures they show.
    shares = {"chips": 0.25, "task_results": 0.3, "execution": 0.2, "artifact": 0.25}
    loads["mixed"] = [
        {**request, "weight": share * request["weight"] / sum(r["weight"] for r in loads[name])}
        for name, share in shares.items()
        for request in loads[name]
    ]
    return loads


def say(line: str, *, error: bool = False) -> None:
    """Write one line of progress at once."""
    stream = sys.stderr if error else sys.stdout
    stream.write(f"{line}\n")
    stream.flush()


def write_private(path: Path, payload: dict[str, Any]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)


def add_seed_arguments(parser: argparse.ArgumentParser) -> None:
    defaults = SeedSpec()
    parser.add_argument("--task-results", type=int, default=defaults.task_results)
    parser.add_argument("--executions", type=int, default=defaults.executions)
    parser.add_argument("--artifacts", type=int, default=defaults.artifacts, help="PNG+JSON pairs")


def check(spec: SeedSpec) -> None:
    with tempfile.TemporaryDirectory(prefix="qdash-bench-") as temporary:
        directory = Path(temporary)
        with disposable_mongod(directory) as mongo:
            manifest = prepare_database(directory, service_environment(directory, mongo), spec)
    say(json.dumps(manifest["counts"], indent=2))
    for name, requests in manifest["workloads"].items():
        say(f"{name}: {len(requests)} requests, e.g. GET {requests[0]['path']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--manifest", type=Path, help="seed the environment's database")
    mode.add_argument("--check", action="store_true", help="try the seeding on its own mongod")
    parser.add_argument("--seed", type=int, default=SeedSpec().seed)
    add_seed_arguments(parser)
    args = parser.parse_args()
    spec = SeedSpec(args.task_results, args.executions, args.artifacts, args.seed)
    if min(spec.task_results, spec.executions, spec.artifacts) < 1:
        parser.error("every count must be at least 1")
    try:
        if args.check:
            check(spec)
        else:
            write_private(args.manifest, seed_database(spec))
    except BenchmarkSetupError as exc:
        say(f"error: {exc}", error=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
