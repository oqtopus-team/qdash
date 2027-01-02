#!/usr/bin/env python3
r"""Record the API responses the static read-only demo of the web UI answers from.

Without ``--base-url``, the script starts a temporary QDash server on the ``qubex_emulator``
simulator, runs the ``qubex_emulator_calibration`` workflow on the ``demo-16q`` chip, records
every response the demo pages read, and stops the server.

``--base-url`` records an already running server instead, as it is: nothing is started on it,
because its backend may be hardware. Such a snapshot holds that server's own measurements, names,
and notes, which no filter can recognize. It needs ``--allow-external-server`` and a directory
outside ``ui/.demo-data`` (the default) and ``ui/public``, which UI builds publish. Review it before anyone else sees it.

The output directory gets ``manifest.json``, which maps request keys to files, ``data/`` with the
response bodies, and ``files/`` with figures and raw data under their own paths.
``ui/src/lib/demo/demoAdapter.ts`` reads it. Account, project, and configuration responses keep only
the fields the UI reads. Host paths, private addresses, and credentials are removed from every
response, and the script fails if a recorded file still holds one.

Usage:
    uv run --all-packages --all-extras python scripts/generate_demo_snapshot.py
    uv run python scripts/generate_demo_snapshot.py --base-url http://127.0.0.1:5714 --token ... \
        --allow-external-server --output-dir /tmp/snapshot-to-review
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise, product
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping

logger = logging.getLogger("generate_demo_snapshot")

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "ui" / ".demo-data"
PUBLISHED_DIRS = (DEFAULT_OUTPUT_DIR, REPO_ROOT / "ui" / "public")
"""Directories a UI build copies whole: the first by a demo build, the second by every build."""
MANIFEST_NAME = "manifest.json"
MANIFEST_SCHEMA = "qdash-demo-snapshot-v1"
"""Marks a directory as a snapshot this script may replace."""

CHIP_ID = "demo-16q"
BACKEND = "qubex_emulator"
FLOW_NAME = "qubex_emulator_calibration"
UI_TIMEZONE = "Asia/Tokyo"

STARTUP_TIMEOUT_SECONDS = 300
SHUTDOWN_TIMEOUT_SECONDS = 60
SESSION_CLOSE_TIMEOUT_SECONDS = 60
POLL_SECONDS = 2.0
DEFAULT_CALIBRATION_RUNS = 3
"""Runs of the workflow, so the demo has an execution history to browse and compare."""
FIGURE_VARIANTS = ("thumbnail", "preview")
"""Sizes of a figure the browsing views show; the full file is recorded as an artifact."""
MAX_EXECUTIONS = 20
"""Newest executions recorded in detail; a server given by ``--base-url`` may hold many more."""
MAX_PAGES = 20
REDACTED = "[redacted]"
TEXT_ARTIFACTS = {".csv", ".json", ".svg", ".txt", ".yaml", ".yml"}
IMAGE_SUFFIXES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/svg+xml": ".svg",
    "image/webp": ".webp",
}
"""Suffixes of recorded images, by which a static host tells their media type."""
EXTERNAL_WARNING = (
    "WARNING: %s holds the data of an external server, not of the simulator. Do not publish it "
    "directly: names, notes, code, and measurements are recorded as they are. Review it first."
)
DEMO_REASON = "Not available in the read-only demo."

# Parameters that do not decide which record a request is about. The UI falls back to a recorded
# request that differs only in these; see `ignoredParams` in ui/src/lib/demo/demoAdapter.ts.
IGNORED_PARAMS: dict[str, list[str]] = {
    "*": [
        "end_at",
        "include_archived",
        "include_qids",
        "include_tasks",
        "limit",
        "start_at",
        "start_from",
        "start_to",
        "timezone",
        "within_days",
        "within_hours",
    ],
    "/provenance/history": ["chip_id"],
    "/task-files/tasks": ["sort_order"],
    # The answer holds every qubit, and the page picks its own.
    "/task-results/timeseries": ["qid"],
}

# Matched against names in snake_case, so `accessToken`, `access_token`, and `X-Access-Token` are
# one name. `api_key_env` and `max_output_tokens` hold no credential.
_SECRET_NAME = re.compile(
    r"(?:^|_)(?:password|passwd|passphrase|pwd|secret|token|jwt|cookie|credential|authorization"
    r"|(?:api|access|private|secret|signing|encryption)_?key)s?$"
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

# Credentials inside a longer text, such as a log line or a connection string.
_CREDENTIALS = (
    # user:password@ of a URL
    (re.compile(r"(?<=://)[^/\s:@\"']*:[^/\s@\"']+(?=@)"), REDACTED),
    # A digit or a Basic header tells a credential from prose such as "basic calibration".
    (re.compile(r"\b(Bearer)\s+(?=\S*\d)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), rf"\1 {REDACTED}"),
    (re.compile(r"\b(Authorization\W+Basic)\s+[\w+/=-]+", re.IGNORECASE), rf"\1 {REDACTED}"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"), REDACTED),  # JSON Web Token
    # Tokens with a vendor prefix: OpenAI and Anthropic, GitHub, Slack, AWS, Google
    (
        re.compile(
            r"\b(?:sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|xox[a-z]-[\w-]{10,}"
            r"|AKIA[A-Z0-9]{16}|AIza[\w-]{30,})"
        ),
        REDACTED,
    ),
    # name=value and "name": "value"
    (
        re.compile(
            r"\b([\w-]*(?:password|passwd|secret|token|api[_-]?key))"
            r"(\\?[\"']?\s*[=:]\s*\\?[\"']?)(?!\[redacted\])[^\s\"'\\,;&()\[\]{}]{8,}",
            re.IGNORECASE,
        ),
        rf"\1\2{REDACTED}",
    ),
)

# Absolute paths of a host. A path inside another one, such as `projects/data/x`, is left alone.
_HOST_PATHS = (
    re.compile(r"(?<![\w.-])/(?:Users|home)/[^/\s\"'\\]+"),
    re.compile(r"(?<![\w.-])/(?:private/)?var/folders/[^/\s]+/[^/\s]+/[A-Z](?=/|\b)"),
    re.compile(
        r"(?<![\w.-])/(?:private/)?(?:root|tmp|var|opt|srv|mnt|media|data|app|workspace|Volumes)"
        r"(?=/[\w.-])"
    ),
    re.compile(r"\b[A-Za-z]:\\+Users\\+[^\\\s\"']+"),
)
_PRIVATE_ORIGIN = re.compile(
    r"\b(https?|mongodb|postgresql|redis|tcp)://(?:127(?:\.\d+){3}|localhost|\[::1\]|0\.0\.0\.0"
    r"|10(?:\.\d+){3}|192\.168(?:\.\d+){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d+){2}"
    r"|[\w.-]+\.(?:local|internal|lan|ts\.net))(?::\d+)?(?![\w.-])",
    re.IGNORECASE,
)
# What must not remain in any recorded file, including binary ones.
_LEAKED_HOME = re.compile(rb"(?<![\w.-])/(?:Users|home)/[\w.-]{2,}/[\w.-]{2,}")

Json = Any
QueryValue = str | int | bool | list[str]


class SnapshotError(RuntimeError):
    """The snapshot cannot be recorded; the message says why."""


def request_key(path: str, params: Mapping[str, QueryValue | None] | None = None) -> str:
    """The manifest key of a request, as ``demoRequestKey`` in the UI builds it.

    It is the path, then the unencoded ``name=value`` pairs in sorted order. Unset parameters and
    the zero offset of a first page are left out.
    """
    pairs: list[str] = []
    for name, value in (params or {}).items():
        for item in value if isinstance(value, list) else [value]:
            if item is None or (name in ("skip", "offset") and str(item) == "0"):
                continue
            text = str(item).lower() if isinstance(item, bool) else str(item)
            pairs.append(f"{name}={text}")
    normalized = "/" + path.strip("/")
    return f"{normalized}?{'&'.join(sorted(pairs))}" if pairs else normalized


def is_secret_name(name: str) -> bool:
    """Whether a field of this name holds a credential, in any naming style."""
    snake = _CAMEL_BOUNDARY.sub("_", name).replace("-", "_").lower()
    return _SECRET_NAME.search(snake) is not None


def _redact(value: Json) -> Json:
    """``value`` with every string in it replaced; numbers and flags are no credentials."""
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return REDACTED if isinstance(value, str) and value else value


@dataclass
class Sanitizer:
    """Removes what identifies the recording host, and credentials, from responses."""

    roots: list[str] = field(default_factory=list)
    """Directories replaced by ``/qdash``, such as the home of the temporary server."""
    secrets: list[str] = field(default_factory=list)
    """Values that must not appear in any recorded file."""

    def text(self, value: str) -> str:
        """``value`` without credentials, host paths, and private addresses."""
        for secret in self.secrets:
            value = value.replace(secret, REDACTED)
        for pattern, replacement in _CREDENTIALS:
            value = pattern.sub(replacement, value)
        # Longest first, so a directory is replaced before its parent.
        for root in sorted(self.roots, key=len, reverse=True):
            value = value.replace(root, "/qdash")
        for pattern in _HOST_PATHS:
            value = pattern.sub("/qdash", value)
        return _PRIVATE_ORIGIN.sub(r"\1://localhost", value)

    def json(self, value: Json) -> Json:
        """``value`` with every string cleaned and credential fields redacted."""
        if isinstance(value, dict):
            return {
                self.text(key): _redact(item) if is_secret_name(key) else self.json(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self.json(item) for item in value]
        return self.text(value) if isinstance(value, str) else value


def holds_records(value: Json) -> bool:
    """Whether a response lists anything; an empty one is the answer to any filter."""
    if isinstance(value, list):
        return bool(value)
    if isinstance(value, dict):
        return any(holds_records(item) for item in value.values() if isinstance(item, dict | list))
    return False


def artifact_target(path: str) -> str:
    """Where a calibration file is stored below ``files/``, as ``demoFileUrl`` in the UI reads it."""
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        msg = f"unsafe artifact path: {path!r}"
        raise SnapshotError(msg)
    return str(PurePosixPath("files", *parts))


class SnapshotWriter:
    """Writes recorded responses and their manifest below ``root``."""

    def __init__(self, root: Path, sanitizer: Sanitizer) -> None:
        self.root = root
        self.sanitizer = sanitizer
        self.entries: dict[str, dict[str, Json]] = {}

    def add(
        self,
        path: str,
        params: Mapping[str, QueryValue | None] | None,
        body: Json,
        *,
        content_type: str = "application/json",
        any_query: bool = False,
    ) -> None:
        """Record ``body`` as the answer to a request. Equal bodies share one file."""
        is_json = content_type == "application/json"
        if is_json:
            text = json.dumps(self.sanitizer.json(body), ensure_ascii=False, separators=(",", ":"))
        else:
            text = self.sanitizer.text(str(body))
        name = self._write_body(text.encode(), ".json" if is_json else ".txt")
        entry: dict[str, Json] = {"file": name}
        if not is_json:
            entry["contentType"] = content_type
        if any_query:
            entry["anyQuery"] = True
        self.entries[self.sanitizer.text(request_key(path, params))] = entry

    def add_image(
        self,
        path: str,
        params: Mapping[str, QueryValue | None] | None,
        content: bytes,
        content_type: str,
    ) -> None:
        """Record an image as the answer to a request; the text of an SVG is cleaned too."""
        suffix = IMAGE_SUFFIXES[content_type]
        if suffix in TEXT_ARTIFACTS:
            content = self.sanitizer.text(content.decode()).encode()
        self.entries[self.sanitizer.text(request_key(path, params))] = {
            "file": self._write_body(content, suffix),
            "contentType": content_type,
        }

    def _write_body(self, content: bytes, suffix: str) -> str:
        """Store a response body named by its hash; return its path below ``root``."""
        name = f"data/{hashlib.sha256(content).hexdigest()[:20]}{suffix}"
        target = self.root / name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return name

    def add_artifact(self, path: str, content: bytes) -> None:
        """Store a calibration file under its own path; the text of a figure is cleaned too."""
        if PurePosixPath(path).suffix.lower() in TEXT_ARTIFACTS:
            with contextlib.suppress(UnicodeDecodeError):
                content = self.sanitizer.text(content.decode()).encode()
        target = self.root / artifact_target(self.sanitizer.text(path))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def manifest(self) -> dict[str, Json]:
        """The contents of ``manifest.json``."""
        return {
            "schema": MANIFEST_SCHEMA,
            "generatedAt": datetime.now(UTC).isoformat(timespec="seconds"),
            "ignoredParams": IGNORED_PARAMS,
            "entries": self.entries,
        }

    def write_manifest(self) -> None:
        text = json.dumps(self.manifest(), ensure_ascii=False, separators=(",", ":"))
        (self.root / MANIFEST_NAME).write_text(text + "\n", encoding="utf-8")

    def check_leaks(self) -> None:
        """Fail when a recorded file still names a secret or a directory of this host."""
        needles = [
            needle.encode() for needle in (*self.sanitizer.secrets, *self.sanitizer.roots) if needle
        ]
        for file in sorted(self.root.rglob("*")):
            if not file.is_file():
                continue
            content = file.read_bytes()
            if any(needle in content for needle in needles) or _LEAKED_HOME.search(content):
                msg = f"{file.relative_to(self.root)} still holds a secret or a host path"
                raise SnapshotError(msg)


# Fields kept of responses that describe people, projects, and settings. A field missing here, such
# as one a later release adds, is dropped rather than published.
USER_FIELDS = ("user_id", "username", "default_project_id", "must_change_password")
PROJECT_FIELDS = (
    *("project_id", "owner_user_id", "owner_username", "name", "default_role", "role"),
    *("created_at", "updated_at"),
)
MEMBER_FIELDS = ("project_id", "user_id", "username", "role", "status")
METRICS_FIELDS = ("qubit_metrics", "coupling_metrics", "color_scale", "cdf_groups")
TASK_FILE_FIELDS = ("default_backend", "default_view_mode", "sort_order")
CAPABILITIES = ("agent_runtime", "agent_sandbox", "mcp", "metric_script_runner", "prefect_proxy")


def keep(body: Mapping[str, Json], fields: Iterable[str]) -> dict[str, Json]:
    """The listed fields of ``body`` that it has."""
    return {name: body[name] for name in fields if name in body}


def _demo_project(body: Mapping[str, Json]) -> Json:
    return {**keep(body, PROJECT_FIELDS), "description": None, "tags": []}


def _demo_member(body: Mapping[str, Json]) -> Json:
    return {**keep(body, MEMBER_FIELDS), "invited_by": None, "last_accessed_at": None}


def for_demo(path: str, body: Json) -> Json:
    """``body`` as the demo shows it: an ordinary user, and no feature that needs a server."""
    if path == "/auth/me":
        return {**keep(body, USER_FIELDS), "display_name": "Demo user", "system_role": "user"}
    if path == "/projects":
        projects = [_demo_project(project) for project in body["projects"]]
        return {"projects": projects, "total": len(projects)}
    if re.fullmatch(r"/projects/[^/]+", path):
        return _demo_project(body)
    if re.fullmatch(r"/projects/[^/]+/members", path):
        members = [_demo_member(member) for member in body["members"]]
        return {"members": members, "total": len(members)}
    if path == "/config/all":
        return {
            "ui": {"task_files": keep(body.get("ui", {}).get("task_files", {}), TASK_FILE_FIELDS)},
            "metrics": keep(body.get("metrics", {}), METRICS_FIELDS),
            "agent": {"enabled": False},
            "capabilities": {
                name: {"available": False, "reason": DEMO_REASON} for name in CAPABILITIES
            },
        }
    if path == "/agent/config":
        task_chat = keep(body.get("task_chat") or {}, ("multimodal", "max_expected_images"))
        return {
            **keep(body, ("response_language", "thinking_language")),
            "enabled": False,
            "task_chat": task_chat,
            "model": None,
            "chat_models": [],
            "evaluation_models": [],
        }
    if path == "/task-files/settings":
        return keep(body, TASK_FILE_FIELDS)
    if path == "/metrics/config":
        return keep(body, METRICS_FIELDS)
    return body


def _checked(response: httpx.Response, action: str) -> Json:
    if response.is_error:
        msg = f"{action} failed: HTTP {response.status_code}: {response.text[:500]}"
        raise SnapshotError(msg)
    return response.json()


class Recorder:
    """Requests what the demo pages read and records every answer."""

    def __init__(self, client: httpx.Client, writer: SnapshotWriter) -> None:
        self.client = client
        self.writer = writer
        self.missing = 0
        """Optional responses the server did not have, such as task results without a note."""

    def _request(self, path: str, params: Mapping[str, QueryValue | None] | None) -> httpx.Response:
        query = {
            name: str(value).lower() if isinstance(value, bool) else value
            for name, value in (params or {}).items()
            if value is not None
        }
        return self.client.get(quote(path, safe="/"), params=query)

    def get(self, path: str, params: Mapping[str, QueryValue | None] | None = None) -> Json:
        """Record a response every demo needs; raise when the server does not answer it."""
        response = self._request(path, params)
        if response.status_code != httpx.codes.OK:
            msg = f"GET {request_key(path, params)}: HTTP {response.status_code}"
            raise SnapshotError(msg)
        body = for_demo(path, response.json())
        self.writer.add(path, params, body)
        return body

    def try_get(
        self,
        path: str,
        params: Mapping[str, QueryValue | None] | None = None,
        *,
        record_as_any: bool = False,
    ) -> Json:
        """Record an optional response; return an empty object when there is none.

        With ``record_as_any``, a response without records also answers other queries.
        """
        response = self._request(path, params)
        if response.status_code != httpx.codes.OK:
            self.missing += 1
            logger.debug("skipped %s: HTTP %s", request_key(path, params), response.status_code)
            return {}
        if "json" not in response.headers.get("content-type", ""):
            media_type = response.headers.get("content-type", "text/plain").split(";")[0]
            self.writer.add(path, params, response.text, content_type=media_type)
            return {}
        body = for_demo(path, response.json())
        self.writer.add(path, params, body)
        if record_as_any and not holds_records(body):
            self.writer.add(path, None, body, any_query=True)
        return body

    def try_image(self, path: str, params: Mapping[str, QueryValue | None]) -> None:
        """Record an optional image, such as the thumbnail of a figure."""
        response = self._request(path, params)
        media_type = response.headers.get("content-type", "").split(";")[0]
        if response.status_code != httpx.codes.OK or media_type not in IMAGE_SUFFIXES:
            self.missing += 1
            logger.debug("skipped %s: HTTP %s", request_key(path, params), response.status_code)
            return
        self.writer.add_image(path, params, response.content, media_type)

    def pages(self, path: str, params: Mapping[str, QueryValue | None], page_size: int) -> Json:
        """Record the pages of a list that reports its ``total``; return the first page."""
        first = self.get(path, {**params, "skip": 0, "limit": page_size})
        end = min(first.get("total") or 0, MAX_PAGES * page_size)
        for skip in range(page_size, end, page_size):
            self.get(path, {**params, "skip": skip, "limit": page_size})
        return first

    def all_items(self, path: str, params: Mapping[str, QueryValue | None], page_size: int) -> None:
        """Record every item of a list as one answer; the UI filters and pages it itself."""
        body: dict[str, Json] = {}
        items: list[Json] = []
        for skip in range(0, MAX_PAGES * page_size, page_size):
            response = self._request(path, {**params, "skip": skip, "limit": page_size})
            body = _checked(response, f"reading {path}")
            items.extend(body["items"])
            if not body["items"] or len(items) >= body["total"]:
                break
        self.writer.add(path, None, {**body, "items": items, "total": len(items), "skip": 0})

    def artifact(self, path: str) -> None:
        response = self.client.get("/executions/artifact", params={"path": path})
        if response.status_code != httpx.codes.OK:
            logger.warning("artifact not recorded (HTTP %s): %s", response.status_code, path)
            return
        self.writer.add_artifact(path, response.content)


def names(items: Iterable[Mapping[str, Json]], key: str) -> list[str]:
    """The distinct non-empty values of ``key``, in order."""
    return list(dict.fromkeys(str(item[key]) for item in items if item.get(key)))


def record_app(rec: Recorder) -> None:
    """Session, project, and settings, which every page reads."""
    rec.get("/auth/me")
    for project in rec.get("/projects")["projects"]:
        rec.try_get(f"/projects/{project['project_id']}")
        rec.try_get(f"/projects/{project['project_id']}/members")
    rec.get("/config/all")
    rec.try_get("/agent/config")
    rec.try_get("/backends")
    # A page may ask for another topology than the chip's while the chip is loading.
    for topology_id in names(rec.try_get("/topology/list").get("topologies", []), "id"):
        rec.try_get(f"/topology/{topology_id}")
    rec.get("/metrics/config")
    rec.try_get("/task-files/backends")
    # Pages outside the demo's scope still open; most of them are empty lists here.
    for path in (
        "/agent-sessions",
        "/cooldowns",
        "/cryostats",
        "/dashboards",
        "/dashboards/templates",
        "/evaluations/executions",
        "/evaluations/runs",
        "/forum/categories",
        "/forum/labels",
        "/forum/posts",
        "/metric-scripts",
        "/metric-scripts/templates",
        "/notifications",
        "/notifications/unread-count",
    ):
        rec.try_get(path, record_as_any=True)


def record_chip(rec: Recorder, chip_id: str) -> tuple[list[str], list[str]]:
    """One chip with its qubits, couplings, and metrics; return the qubit IDs and dates."""
    base = f"/chips/{chip_id}"
    chip = rec.get(base)
    if chip.get("topology_id"):
        rec.get(f"/topology/{chip['topology_id']}")
    dates = [str(date) for date in rec.get(f"{base}/dates")["data"]]
    for mux_id in rec.get(f"{base}/muxes")["muxes"]:
        rec.try_get(f"{base}/muxes/{mux_id}")
    qids = names(rec.get(f"{base}/qubits")["qubits"], "qid")
    for qid in qids:
        rec.get(f"{base}/qubits/{qid}")
        rec.try_get(f"/calibrations/manual-edits/{qid}", {"chip_id": chip_id})
    couplings = names(rec.get(f"{base}/couplings")["couplings"], "qid")
    for coupling_id in couplings:
        rec.get(f"{base}/couplings/{coupling_id}")
        rec.try_get(f"/calibrations/manual-edits/{coupling_id}", {"chip_id": chip_id})
    for name in ("metrics/summary", "deletion-impact"):
        rec.try_get(f"{base}/{name}")

    metrics_path = f"/metrics/chips/{chip_id}"
    for mode in ("latest", "best", "average"):
        metrics = rec.get(f"{metrics_path}/metrics", {"selection_mode": mode})
    for group, kind in (("qubit_metrics", "qubits"), ("coupling_metrics", "couplings")):
        for metric, values in (metrics.get(group) or {}).items():
            for target in values or {}:
                rec.try_get(
                    f"{metrics_path}/{kind}/{target}/series",
                    {"metric": metric, "limit": 100, "within_days": 365},
                )
    return qids, dates


def record_executions(rec: Recorder, chip_id: str, dates: list[str]) -> list[Json]:
    """The execution lists, activity charts, and details; return the details."""
    scope = {"chip_id": chip_id}
    day_filters: list[dict[str, str]] = [
        {},
        *({"date": date, "timezone": UI_TIMEZONE} for date in dates),
    ]
    for day in day_filters:
        rec.pages("/executions", {**scope, **day}, 20)
        rec.pages("/executions/groups", {**scope, **day}, 20)
    # The execution page looks for the previous run in this window.
    listed = rec.get("/executions", {**scope, "limit": 50})["executions"]

    rec.get("/executions/activity", {"days": 30, "timezone": UI_TIMEZONE})
    for days, granularity in ((7, "6h"), (30, "day"), (90, "day")):
        rec.get(
            "/executions/activity",
            {**scope, "days": days, "timezone": UI_TIMEZONE, "granularity": granularity},
        )
    rec.try_get("/executions/lock-status")

    execution_ids = names(listed, "execution_id")
    details = []
    for execution_id in execution_ids[:MAX_EXECUTIONS]:
        details.append(rec.get(f"/executions/{execution_id}"))
        rec.get(f"/executions/{execution_id}/graph")
        rec.try_get(f"/executions/{execution_id}/triage")
    for after, before in pairwise(execution_ids[: MAX_EXECUTIONS + 1]):
        rec.try_get(
            "/provenance/compare",
            {"execution_id_before": before, "execution_id_after": after},
        )

    sessions = rec.try_get("/calibration-sessions", {"limit": 50})
    for session_id in names(sessions.get("items", []), "calibration_session_id"):
        base = f"/calibration-sessions/{session_id}"
        session = rec.try_get(base)
        for suffix in ("/decisions", "/audit"):
            rec.try_get(f"{base}{suffix}")
        # The session page and the pages of a run's executions show its planned workflow.
        for run_id in names(session.get("runs", []), "run_id"):
            rec.try_get(f"{base}/runs/{run_id}")
    return details


def count_paths(value: Json) -> int:
    """The number of files a path field names; an execution may give one path as a string."""
    if isinstance(value, list):
        return len(value)
    return 1 if isinstance(value, str) and value else 0


def add_figure_count(counts: dict[str, int], task_id: str, count: int) -> None:
    counts[task_id] = max(counts.get(task_id, 0), count)


def record_task_results(
    rec: Recorder, chip_id: str, qids: list[str], dates: list[str], executions: list[Json]
) -> list[Json]:
    """The task-result lists, histories, details, and files; return the details."""
    backend = rec.get("/task-files/settings").get("default_backend") or BACKEND
    catalog = rec.get("/task-files/tasks", {"backend": backend})["tasks"]
    results = [task for execution in executions for task in execution.get("task") or []]
    task_names = names([*results, *catalog], "name")

    rec.all_items("/task-results", {"chip_id": chip_id}, 100)

    # The chip page keeps the selected task between its views, so both kinds ask for every task.
    latest: list[Json] = []
    for task, kind in product(task_names, ("qubits", "couplings")):
        scope = {"chip_id": chip_id, "task": task}
        path = f"/task-results/{kind}/latest/summary"
        body = rec.try_get(path, scope)
        found = [item for item in body.get("result", {}).values() if item.get("task_id")]
        latest.extend(found)
        # A summary may hold only plain values, so `record_as_any` would take it for no record.
        if body and not found:
            rec.writer.add(path, None, body, any_query=True)
        for date in dates:
            rec.try_get(
                f"/task-results/{kind}/history", {**scope, "date": date}, record_as_any=True
            )
    for task, qid in product(task_names, qids):
        rec.try_get(f"/task-results/qubits/{qid}/history", {"chip_id": chip_id, "task": task})

    # A result whose detail is not recorded still shows its figures, so the counts the executions
    # and the latest summaries give are kept too.
    figure_counts: dict[str, int] = {}
    for task in results:
        if task.get("task_id"):
            add_figure_count(
                figure_counts, str(task["task_id"]), count_paths(task.get("figure_path"))
            )
    for item in latest:
        if item.get("task_id"):
            add_figure_count(
                figure_counts, str(item["task_id"]), int(item.get("figure_count") or 0)
            )
    details = []
    # The inspector opens the latest results, which may belong to executions not recorded above.
    for task_id in names([*results, *latest], "task_id"):
        detail = rec.try_get(f"/tasks/{task_id}/result")
        if not detail:
            continue
        details.append(detail)
        add_figure_count(figure_counts, task_id, count_paths(detail.get("figure_path")))
        rec.try_get("/evaluations", {"task_id": task_id}, record_as_any=True)
        for key in ("figure_path", "json_figure_path", "raw_data_path"):
            for path in detail.get(key) or []:
                rec.artifact(path)
        for path in detail.get("raw_data_path") or []:
            rec.try_get("/executions/artifact/metadata", {"path": path})
            if path.endswith(".nc"):
                rec.try_get("/executions/artifact/preview", {"path": path})

    # Browsing views show thumbnails, and their previews show a larger rendition.
    for task_id, count in figure_counts.items():
        for figure_index, variant in product(range(count), FIGURE_VARIANTS):
            rec.try_image(f"/task-results/{task_id}/figures/{figure_index}", {"variant": variant})
    return details


def record_analysis(rec: Recorder, chip_id: str) -> None:
    """The time series of every metric, for each execution tag."""
    tags = names(rec.try_get("/tags").get("tags", []), "name")
    config = rec.get("/metrics/config")
    metrics = [*config.get("qubit_metrics", {}), *config.get("coupling_metrics", {})]
    # The API requires a window; the demo ignores it, so record everything up to now.
    window = {
        "start_at": "2020-01-01T00:00:00Z",
        "end_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for metric, tag in product(metrics, (None, *tags)):
        rec.try_get(
            "/task-results/timeseries",
            {"chip_id": chip_id, "parameter": metric, "tag": tag, **window},
        )


def record_provenance(rec: Recorder, task_results: list[Json]) -> None:
    """Parameter histories and the lineage graph of every recorded version."""
    for name in ("stats", "executions", "changes", "degradation-trends"):
        rec.try_get(f"/provenance/{name}")
    parameters = dict.fromkeys(
        (parameter, str(result["qid"]))
        for result in task_results
        if result.get("qid")
        for key in ("output_parameters", "input_parameters")
        for parameter in result.get(key) or {}
    )
    entity_ids: dict[str, None] = {}
    for parameter, qid in parameters:
        history = rec.try_get(
            "/provenance/history", {"parameter_name": parameter, "qid": qid, "limit": 50}
        )
        entity_ids.update(dict.fromkeys(names(history.get("versions", []), "entity_id")))
    for entity_id in entity_ids:
        # The panel shows direct links; the graph dialog shows the whole ancestry.
        for depth in (1, 20):
            rec.try_get(f"/provenance/lineage/{entity_id}", {"max_depth": depth})
        rec.try_get(f"/provenance/impact/{entity_id}", {"max_depth": 1})


def record_workflows(rec: Recorder, chip_id: str) -> None:
    """Saved flows with their source and plan, templates, and task knowledge."""
    for flow_name in names(rec.get("/flows")["flows"], "name"):
        rec.get(f"/flows/{flow_name}")
        rec.try_get(f"/flows/{flow_name}/schedules")
        rec.try_get(f"/flows/{flow_name}/execution-plan", {"chip_id": chip_id})
    rec.try_get("/flows/schedules")
    templates = rec.get("/flows/templates")
    for template_id in names(templates, "id"):
        rec.try_get(f"/flows/templates/{template_id}")
    for backend in names(templates, "backend"):
        rec.try_get("/flows/templates", {"backend": backend})
    helpers = rec.try_get("/flows/helpers")
    for filename in helpers or []:
        rec.try_get(f"/flows/helpers/{filename}")
    for source in (None, BACKEND):
        rec.try_get("/chips/config-sources", {"backend": source})

    for task_name in names(rec.get("/task-knowledge")["items"], "name"):
        rec.try_get(f"/tasks/{task_name}/knowledge")
        rec.try_get(f"/tasks/{task_name}/knowledge/markdown")


def record_snapshot(rec: Recorder) -> None:
    """Record every response the demo pages read."""
    logger.info("recording the app, the chip, and its metrics")
    record_app(rec)
    chip_ids = names(rec.get("/chips")["chips"], "chip_id")
    if CHIP_ID not in chip_ids:
        msg = f"the server has no {CHIP_ID} chip; start it with --demo"
        raise SnapshotError(msg)
    qids, dates = record_chip(rec, CHIP_ID)
    logger.info("recording executions and task results")
    executions = record_executions(rec, CHIP_ID, dates)
    task_results = record_task_results(rec, CHIP_ID, qids, dates, executions)
    if not task_results:
        msg = f"the {CHIP_ID} chip has no task results; run {FLOW_NAME} first"
        raise SnapshotError(msg)
    for username in names(task_results, "username"):
        rec.try_get("/users/avatars", {"username": [username]}, record_as_any=True)
    logger.info("recording analysis, provenance, and workflows")
    record_analysis(rec, CHIP_ID)
    record_provenance(rec, task_results)
    record_workflows(rec, CHIP_ID)


@dataclass(frozen=True)
class Server:
    """A QDash server to record and what must be removed from its answers."""

    api_url: str
    token: str | None
    project_id: str | None = None
    sanitizer: Sanitizer = field(default_factory=Sanitizer)

    @contextlib.contextmanager
    def client(self) -> Generator[httpx.Client]:
        headers = {}
        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.project_id is not None:
            headers["X-Project-Id"] = self.project_id
        with httpx.Client(base_url=self.api_url, headers=headers, timeout=120) as client:
            yield client


def host_roots(*directories: Path) -> list[str]:
    """The directories as given and resolved: macOS reports ``/var`` as ``/private/var``."""
    return list(dict.fromkeys(str(path) for item in directories for path in (item.resolve(), item)))


def external_server(base_url: str, token: str | None) -> Server:
    """The running server at ``base_url``, the address of its web UI or its API."""
    api_url = base_url.rstrip("/")
    if not api_url.endswith("/api"):
        api_url += "/api"
    server = Server(api_url, token)
    with server.client() as client:
        response = client.get("/auth/me")
        if response.status_code != httpx.codes.OK:
            msg = f"{api_url} refused the session (HTTP {response.status_code}); pass --token"
            raise SnapshotError(msg)
        project_id = response.json().get("default_project_id")
        projects = client.get("/projects").json().get("projects", [])
    project_id = project_id or next(iter(names(projects, "project_id")), None)
    secrets = [token] if token is not None else []
    return Server(api_url, token, project_id, Sanitizer(host_roots(REPO_ROOT), secrets))


def _log_tail(log_file: Path, lines: int = 30) -> str:
    text = log_file.read_text(encoding="utf-8", errors="replace")
    return "\n".join(text.splitlines()[-lines:])


def _read_json(path: Path) -> Json:
    """The JSON file at ``path``, or None while it is missing or incomplete."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sign_in(home: Path) -> Server | None:
    """Sign in to the temporary server in ``home``, or None while it is still starting."""
    state = _read_json(home / "run" / "server.json")
    credentials = _read_json(home / "config" / "admin-credentials.json")
    if not state or not credentials:
        return None
    api_url = f"http://127.0.0.1:{state['ports']['api']}/api"
    login = {"username": credentials["username"], "password": credentials["password"]}
    try:
        response = httpx.post(f"{api_url}/auth/login", data=login, timeout=10)
    except httpx.TransportError:
        return None
    if response.status_code != httpx.codes.OK:
        return None
    session = response.json()
    token = session["access_token"]
    # The home first: it is inside the temporary directory the log is in.
    sanitizer = Sanitizer(host_roots(home, home.parent, REPO_ROOT), [token, login["password"]])
    return Server(api_url, token, session.get("default_project_id"), sanitizer)


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop the server and let it stop its own services."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=SHUTDOWN_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning("the QDash server did not stop in time; killing it")
        process.kill()
        process.wait()


@contextlib.contextmanager
def temporary_server() -> Generator[Server]:
    """Run a QDash server on the simulator and stop it when the block ends."""
    # A temporary directory of its own, so the home the server creates in it is found by name.
    with tempfile.TemporaryDirectory(prefix="qdash-demo-", ignore_cleanup_errors=True) as name:
        directory = Path(name)
        log_file = directory / "server.log"
        command = [sys.executable, "-m", "qdash.cli", "server", "start"]
        command += ["--ephemeral", "--demo", "--no-ui", "--no-show-login", "--no-agent", "--no-mcp"]
        with log_file.open("wb") as log:
            process = subprocess.Popen(
                command,
                cwd=REPO_ROOT,
                env={**os.environ, "TMPDIR": name},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        try:
            deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
            server = None
            while server is None:
                if process.poll() is not None:
                    msg = f"the QDash server exited during startup:\n{_log_tail(log_file)}"
                    raise SnapshotError(msg)
                if time.monotonic() > deadline:
                    msg = f"the QDash server did not start in time:\n{_log_tail(log_file)}"
                    raise SnapshotError(msg)
                time.sleep(POLL_SECONDS)
                home = next(directory.glob("qdash-ephemeral-*"), None)
                server = _sign_in(home) if home else None
            logger.info("QDash server ready at %s", server.api_url)
            yield server
        finally:
            _stop(process)


def run_calibration(
    client: httpx.Client, timeout: float, runs: int = DEFAULT_CALIBRATION_RUNS
) -> None:
    """Save the emulator workflow and run it ``runs`` times on the demo chip, one after another.

    ``timeout`` bounds the wait for all runs together.
    """
    template = _checked(client.get(f"/flows/templates/{FLOW_NAME}"), "reading the template")
    # As `mise run dev` saves it; without the chip ID the flow would ask for the default chip.
    flow = {
        "name": FLOW_NAME,
        "description": template["description"],
        "code": template["code"],
        "flow_function_name": template["function_name"],
        "chip_id": CHIP_ID,
        "backend": BACKEND,
        "tags": ["demo"],
        "default_parameters": {
            "chip_id": CHIP_ID,
            "backend_name": BACKEND,
            "mux_ids": [0, 1, 2, 3],
            "execution_mode": "parallel_by_mux",
        },
    }
    _checked(client.post("/flows", json=flow), "saving the workflow")
    deadline = time.monotonic() + timeout
    for number in range(1, runs + 1):
        if time.monotonic() > deadline:
            msg = f"no time left to start run {number} of {runs}; all runs had {timeout:g} s"
            raise SnapshotError(msg)
        _run_once(client, number, runs, deadline, timeout)


def _run_once(
    client: httpx.Client, number: int, runs: int, deadline: float, timeout: float
) -> None:
    """Start one run of the saved workflow and wait until it and its session have finished."""
    run = _checked(client.post(f"/flows/{FLOW_NAME}/execute", json={}), "starting the workflow")
    execution_id = run["execution_id"]
    logger.info("running %s (%d of %d) as %s", FLOW_NAME, number, runs, execution_id)
    while True:
        execution = _checked(client.get(f"/executions/{execution_id}"), "reading the execution")
        status = execution["status"]
        if status == "completed":
            break
        if status in ("failed", "cancelled"):
            msg = f"execution {execution_id} {status}: {execution.get('message')}"
            raise SnapshotError(msg)
        if time.monotonic() > deadline:
            msg = f"execution {execution_id} is still {status}; all runs had {timeout:g} s"
            raise SnapshotError(msg)
        time.sleep(POLL_SECONDS)
    # QDash closes the run's automatic calibration session shortly after the run; an open one would
    # look unfinished forever, and the next run must not start inside it.
    session_id = run.get("calibration_session_id")
    if session_id is None:
        return
    session_deadline = min(deadline, time.monotonic() + SESSION_CLOSE_TIMEOUT_SECONDS)
    while True:
        response = client.get(f"/calibration-sessions/{session_id}")
        session = _checked(response, "reading the calibration session")
        if session.get("status") != "open":
            return
        if time.monotonic() > session_deadline:
            msg = f"calibration session {session_id} of execution {execution_id} is still open"
            raise SnapshotError(msg)
        time.sleep(POLL_SECONDS)


def write_snapshot(server: Server, output_dir: Path) -> None:
    """Record ``server`` and replace ``output_dir``, only after everything succeeded."""
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".demo-data-", dir=output_dir.parent) as staging:
        root = Path(staging) / "snapshot"
        root.mkdir()
        writer = SnapshotWriter(root, server.sanitizer)
        with server.client() as client:
            recorder = Recorder(client, writer)
            record_snapshot(recorder)
        writer.write_manifest()
        writer.check_leaks()
        if output_dir.exists():
            shutil.rmtree(output_dir)
        root.rename(output_dir)
    size = sum(file.stat().st_size for file in output_dir.rglob("*") if file.is_file())
    logger.info(
        "recorded %d responses in %s (%.0f MB); the server had no answer to %d optional ones",
        len(writer.entries),
        output_dir,
        size / 1e6,
        recorder.missing,
    )


def check_output_dir(output_dir: Path) -> None:
    """Refuse to replace a directory that is not an earlier snapshot of this script."""
    if not output_dir.exists():
        return
    if not output_dir.is_dir():
        msg = f"{output_dir} is not a directory"
        raise SnapshotError(msg)
    if not any(output_dir.iterdir()):
        return
    manifest = _read_json(output_dir / MANIFEST_NAME)
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        msg = (
            f"{output_dir} is not empty and holds no {MANIFEST_NAME} of a demo snapshot; "
            "choose another directory or delete it yourself"
        )
        raise SnapshotError(msg)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record the API responses of the static read-only demo."
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--base-url",
        help="record this running server, without starting a workflow, instead of a temporary one",
    )
    parser.add_argument(
        "--allow-external-server",
        action="store_true",
        help=(
            "acknowledge that a --base-url snapshot holds that server's own data and must be "
            "reviewed before it is published"
        ),
    )
    parser.add_argument("--token", help="access token of the --base-url server")
    parser.add_argument(
        "--timeout",
        type=float,
        default=900,
        help="seconds to wait for all calibration runs together (default: %(default)s)",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_CALIBRATION_RUNS,
        help="times to run the calibration workflow (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.token and not args.base_url:
        parser.error("--token needs --base-url")
    if args.allow_external_server and not args.base_url:
        parser.error("--allow-external-server needs --base-url")
    if args.base_url:
        if not args.allow_external_server:
            parser.error(
                "--base-url records the data of a real server; pass --allow-external-server to "
                "confirm that you will review the snapshot before publishing it"
            )
        output_dir = args.output_dir.resolve()
        if any(output_dir.is_relative_to(published.resolve()) for published in PUBLISHED_DIRS):
            parser.error(
                "--base-url needs an --output-dir outside ui/.demo-data (the default) and ui/public, "
                "which UI builds publish"
            )
    return args


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = parse_args(argv)
    output_dir = args.output_dir.resolve()
    try:
        check_output_dir(output_dir)
        if args.base_url:
            logger.warning(EXTERNAL_WARNING, output_dir)
            write_snapshot(external_server(args.base_url, args.token), output_dir)
            logger.warning(EXTERNAL_WARNING, output_dir)
        else:
            with temporary_server() as server:
                with server.client() as client:
                    run_calibration(client, args.timeout, args.runs)
                write_snapshot(server, output_dir)
    except (SnapshotError, httpx.HTTPError) as error:
        logger.error("error: %s", error)  # noqa: TRY400 - the message says what went wrong
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
