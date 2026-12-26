"""Demo chip 64Q with calibration results in two cool-downs.

``demo_chip`` creates only what the project is missing and deletes only what it created.
Overview reads its values from ``task_result_history`` by start time, and no API writes
results with a past time, so they are inserted through the user-flow-worker container, which
runs both in the full stack and in ``task dev-local``.
"""

from __future__ import annotations

import contextlib
import json
import random
import subprocess
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from common import ApiClient, cleanup_on_stop, delete_record

if TYPE_CHECKING:
    from collections.abc import Iterator

CHIP_ID = "64Q"
CHIP_SIZE = 64
CRYO_ID = "dr-demo"
PAST_COOLDOWN: dict[str, Any] = {
    "cooldown_id": "CD-2026-10A",
    "started_at": "2026-10-01T00:00:00",
    "ended_at": "2026-10-20T00:00:00",
}
ACTIVE_COOLDOWN: dict[str, Any] = {
    "cooldown_id": "CD-2026-10B",
    "started_at": "2026-10-21T00:00:00",
    "ended_at": None,
}
COOLDOWNS = (PAST_COOLDOWN, ACTIVE_COOLDOWN)
METRIC_KEY = "qubit_frequency"
# Days well inside each cool-down, so time zones cannot move a result out of its range.
RESULT_DAYS = ("2026-10-05", "2026-10-10", "2026-10-15", "2026-10-24", "2026-10-28")
SEED_TAG = "docs-gif-seed"
WORKER_SERVICE = "user-flow-worker"

INSERT_CODE = """
from datetime import datetime, timezone

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.initialize import initialize
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

initialize()
documents = []
for result in payload["results"]:
    measured_at = datetime.fromisoformat(result["day"]).replace(hour=12, tzinfo=timezone.utc)
    documents.append(
        TaskResultHistoryDocument(
            project_id=payload["project_id"],
            username=payload["username"],
            task_id=f"{payload['tag']}-{result['day']}-{result['qid']}",
            name="CheckQubitFrequency",
            upstream_id="",
            status="completed",
            message="",
            input_parameters={},
            output_parameters={
                payload["metric"]: {"value": result["value"], "unit": "GHz", "error": 0.0}
            },
            output_parameter_names=[payload["metric"]],
            note={},
            figure_path=[],
            json_figure_path=[],
            raw_data_path=[],
            start_at=measured_at,
            end_at=measured_at,
            elapsed_time=1.0,
            task_type="qubit",
            system_info=SystemInfoModel(),
            qid=result["qid"],
            execution_id=f"{payload['tag']}-{result['day']}",
            tags=[payload["tag"]],
            chip_id=payload["chip_id"],
        )
    )
TaskResultHistoryDocument.insert_many(documents)
"""

DELETE_CODE = """
from qdash.dbmodel.initialize import initialize
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

initialize()
TaskResultHistoryDocument.find(
    {
        "project_id": payload["project_id"],
        "chip_id": payload["chip_id"],
        "tags": payload["tag"],
    }
).delete().run()
"""


def _docker(*args: str, stdin: str | None = None, timeout_s: float = 120) -> str:
    """Run the Docker CLI and return its output, or stop with its error."""
    result = subprocess.run(  # noqa: S603 - fixed arguments.
        ["docker", *args],  # noqa: S607 - local Docker CLI.
        input=stdin,
        capture_output=True,
        encoding="utf-8",
        timeout=timeout_s,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"docker {args[0]} failed: {result.stderr.strip()[-2000:]}")
    return result.stdout


def service_container(env: dict[str, str], service: str) -> str:
    """Return the ``service`` container of the stack that serves ``UI_PORT``.

    Several QDash stacks may run on one host, so start from the published port.
    """
    port = env.get("UI_PORT", "5714")
    label = "com.docker.compose.project"
    projects = set(
        _docker(
            "ps", "--filter", f"publish={port}", "--format", f'{{{{.Label "{label}"}}}}'
        ).split()
    )
    if len(projects) != 1:
        raise SystemExit(f"Expected one Docker Compose stack on port {port}, found {len(projects)}")
    containers = _docker(
        "ps",
        "-q",
        "--filter",
        f"label={label}={projects.pop()}",
        "--filter",
        f"label=com.docker.compose.service={service}",
    ).split()
    if len(containers) != 1:
        raise SystemExit(f"Expected one {service} container, found {len(containers)}")
    return containers[0]


def run_in_worker(
    container: str, code: str, payload: dict[str, Any], *, timeout_s: float = 120
) -> str:
    """Run Python in the worker container with ``payload`` defined and return its output."""
    script = f"import json\npayload = json.loads({json.dumps(payload)!r})\n{code}"
    return _docker(
        "exec", "-i", container, "/app/.venv/bin/python", "-", stdin=script, timeout_s=timeout_s
    )


def demo_results() -> list[dict[str, Any]]:
    """Return repeatable qubit frequencies that drift between measurement days."""
    rng = random.Random(64)  # noqa: S311 - demo values, not cryptography.
    base = [rng.uniform(4.2, 5.8) for _ in range(CHIP_SIZE)]
    return [
        {"qid": str(qid), "day": day, "value": round(base[qid] + rng.gauss(0, 0.04), 4)}
        for day in RESULT_DAYS
        for qid in range(CHIP_SIZE)
    ]


def _has_results(api: ApiClient, headers: dict[str, str], cooldown: dict[str, Any]) -> bool:
    """Report whether Overview has a value to show for the cool-down."""
    query = {"selection_mode": "latest", "start_at": cooldown["started_at"]}
    if cooldown["ended_at"]:
        query["end_at"] = cooldown["ended_at"]
    metrics = api.request(
        "GET", f"/metrics/chips/{CHIP_ID}/metrics?{urlencode(query)}", headers=headers
    )
    return bool(metrics["qubit_metrics"].get(METRIC_KEY))


def _check_existing_chip(api: ApiClient, headers: dict[str, str]) -> None:
    """Stop before changing anything when an existing 64Q cannot be recorded as it is."""
    current = api.request("GET", f"/chips/{CHIP_ID}", headers=headers).get("current_cooldown_id")
    if current not in (None, ACTIVE_COOLDOWN["cooldown_id"]):
        raise SystemExit(
            f"{CHIP_ID} is in cool-down {current!r}; recording would replace it with"
            f" {ACTIVE_COOLDOWN['cooldown_id']!r}. Set DOCS_GIF_PROJECT_ID to another project."
        )
    for cooldown in COOLDOWNS:
        if not _has_results(api, headers, cooldown):
            raise SystemExit(
                f"{CHIP_ID} exists but has no {METRIC_KEY} results in"
                f" {cooldown['cooldown_id']}. The macro adds demo results only to a chip it"
                f" creates; delete {CHIP_ID} or set DOCS_GIF_PROJECT_ID to another project."
            )


@contextlib.contextmanager
def demo_chip(env: dict[str, str], project_id: str) -> Iterator[None]:
    """Provide 64Q with results in both cool-downs for one recording.

    An existing chip is used as it is. Whatever this creates is deleted on exit, including
    after a failure, a timeout, or Ctrl-C; records that already existed stay.
    """
    api = ApiClient.admin(env)
    headers = {"X-Project-Id": project_id}

    def delete(path: str) -> None:
        """Delete one record of the recording project."""
        delete_record(env, path, headers)

    chips = api.request("GET", "/chips", headers=headers)["chips"]
    chip_exists = any(chip["chip_id"] == CHIP_ID for chip in chips)
    if chip_exists:
        _check_existing_chip(api, headers)
    cryostats = api.request("GET", "/cryostats", headers=headers)["cryostats"]
    cooldowns = {
        cooldown["cooldown_id"]: cooldown
        for cooldown in api.request("GET", "/cooldowns", headers=headers)["cooldowns"]
    }

    # The stack undoes the steps in reverse order and continues when one of them fails. Each
    # undo is registered before its step, since a failed request may have created something.
    with cleanup_on_stop(), contextlib.ExitStack() as cleanup:
        if not chip_exists:
            container = service_container(env, WORKER_SERVICE)
            seed = {"project_id": project_id, "chip_id": CHIP_ID, "tag": SEED_TAG}
            cleanup.callback(delete, f"/chips/{CHIP_ID}?force=true")
            api.request(
                "POST",
                "/chips",
                {"chip_id": CHIP_ID, "size": CHIP_SIZE, "config": {"create": False}},
                headers=headers,
            )
            # Deleting a chip keeps its task results, so delete them separately.
            cleanup.callback(run_in_worker, container, DELETE_CODE, seed)
            run_in_worker(
                container,
                DELETE_CODE + INSERT_CODE,
                {
                    **seed,
                    "username": env["QDASH_ADMIN_USERNAME"],
                    "metric": METRIC_KEY,
                    "results": demo_results(),
                },
            )
        if not any(cryostat["cryo_id"] == CRYO_ID for cryostat in cryostats):
            cleanup.callback(delete, f"/cryostats/{CRYO_ID}")
            api.request(
                "POST",
                "/cryostats",
                {"cryo_id": CRYO_ID, "name": "Demo dilution refrigerator"},
                headers=headers,
            )
        for cooldown in COOLDOWNS:
            path = f"/cooldowns/{cooldown['cooldown_id']}"
            existing = cooldowns.get(cooldown["cooldown_id"])
            if existing is None:
                cleanup.callback(delete, path)
                api.request(
                    "POST",
                    "/cooldowns",
                    {**cooldown, "cryo_id": CRYO_ID, "chip_ids": []},
                    headers=headers,
                )
            # Assign the chip in its own step: naming it while creating an ended cool-down
            # would clear the chip's current one.
            if existing is None or CHIP_ID not in existing["chip_ids"]:
                cleanup.callback(delete, f"{path}/chips/{CHIP_ID}")
                api.request("POST", f"{path}/chips/{CHIP_ID}", headers=headers)
        # The current cool-down sets the default scope of Overview.
        chip = api.request("GET", f"/chips/{CHIP_ID}", headers=headers)
        if chip.get("current_cooldown_id") != ACTIVE_COOLDOWN["cooldown_id"]:
            raise SystemExit(
                f"{CHIP_ID} current cool-down is {chip.get('current_cooldown_id')!r}, "
                f"expected {ACTIVE_COOLDOWN['cooldown_id']!r}"
            )
        yield


@contextlib.contextmanager
def demo_task_results(env: dict[str, str], project_id: str) -> Iterator[None]:
    """Make sure the project lists a task result, adding ``demo_chip`` when it has none."""
    results = ApiClient.admin(env).request(
        "GET", "/task-results?limit=1", headers={"X-Project-Id": project_id}
    )["items"]
    with contextlib.nullcontext() if results else demo_chip(env, project_id):
        yield
