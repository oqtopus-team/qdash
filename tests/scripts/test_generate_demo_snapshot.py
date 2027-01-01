"""Recording the API snapshot of the static demo, without a server."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "generate_demo_snapshot.py"


@pytest.fixture(scope="session")
def script() -> Any:
    spec = importlib.util.spec_from_file_location("generate_demo_snapshot", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves the postponed annotations of the module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def writer(script: Any, tmp_path: Path) -> Any:
    sanitizer = script.Sanitizer(
        roots=["/tmp/qdash-ephemeral-x", "/tmp"], secrets=["s3cret-token-value"]
    )
    return script.SnapshotWriter(tmp_path / "snapshot", sanitizer)


def recorded(writer: Any, key: str) -> Any:
    return json.loads((writer.root / writer.entries[key]["file"]).read_text())


@pytest.mark.parametrize(
    ("path", "params", "key"),
    [
        ("/chips", None, "/chips"),
        ("chips/", {}, "/chips"),
        ("/task-results", {"skip": 0, "limit": 50, "status": None}, "/task-results?limit=50"),
        ("/task-results", {"skip": 50, "limit": 50}, "/task-results?limit=50&skip=50"),
        ("/flows", {"include_archived": True}, "/flows?include_archived=true"),
        ("/users/avatars", {"username": ["b", "a"]}, "/users/avatars?username=a&username=b"),
        # Unencoded, as the UI builds it after decoding its request.
        (
            "/provenance/lineage/t1:0:e1",
            {"date": "2026-01-01T00:00:00+09:00"},
            "/provenance/lineage/t1:0:e1?date=2026-01-01T00:00:00+09:00",
        ),
    ],
)
def test_request_key(script: Any, path: str, params: Any, key: str) -> None:
    assert script.request_key(path, params) == key


def test_sanitizer_removes_host_details(script: Any) -> None:
    sanitizer = script.Sanitizer(
        roots=["/tmp", "/private/tmp/home"], secrets=["s3cret-token-value"]
    )

    assert sanitizer.json(
        {
            "path": "/private/tmp/home/data/fig.png",
            "message": "no file /Users/alice/x and /home/bob/y",
            "url": "http://127.0.0.1:5714/prefect/runs/1",
            "nested": [{"note": "token s3cret-token-value"}],
            "access_token": "abc",
            "admin_password": "abc",
            "api_key": "",
            "max_output_tokens": 8192,
            "value": 0,
            "missing": None,
        }
    ) == {
        "path": "/qdash/data/fig.png",
        "message": "no file /qdash/x and /qdash/y",
        "url": "http://localhost/prefect/runs/1",
        "nested": [{"note": "token [redacted]"}],
        "access_token": "[redacted]",
        "admin_password": "[redacted]",
        "api_key": "",
        "max_output_tokens": 8192,
        "value": 0,
        "missing": None,
    }


def test_manifest_lists_the_recorded_files(script: Any, writer: Any) -> None:
    writer.add("/chips", None, {"chips": [1]})
    writer.add("/chips", {"limit": 5}, {"chips": [1]})
    writer.add("/tasks/A/knowledge/markdown", None, "# A", content_type="text/markdown")
    writer.add("/forum/posts", None, {"posts": []}, any_query=True)
    writer.write_manifest()

    manifest = json.loads((writer.root / "manifest.json").read_text())

    assert manifest["schema"] == "qdash-demo-snapshot-v1"
    assert manifest["ignoredParams"] == script.IGNORED_PARAMS
    entries = manifest["entries"]
    assert entries["/chips"] == entries["/chips?limit=5"]  # equal bodies share a file
    assert recorded(writer, "/chips") == {"chips": [1]}
    markdown = entries["/tasks/A/knowledge/markdown"]
    assert markdown["contentType"] == "text/markdown"
    assert (writer.root / markdown["file"]).read_text() == "# A"
    assert entries["/forum/posts"]["anyQuery"] is True


def test_keys_name_the_paths_the_ui_reads_from_sanitized_answers(writer: Any) -> None:
    path = "/tmp/qdash-ephemeral-x/data/raw.nc"
    writer.add("/tasks/1/result", None, {"raw_data_path": [path]})
    writer.add("/executions/artifact/metadata", {"path": path}, {"size_bytes": 3})
    writer.add_artifact(path, b"raw")

    assert recorded(writer, "/tasks/1/result") == {"raw_data_path": ["/qdash/data/raw.nc"]}
    assert "/executions/artifact/metadata?path=/qdash/data/raw.nc" in writer.entries
    assert (writer.root / "files/qdash/data/raw.nc").read_bytes() == b"raw"


@pytest.mark.parametrize("path", ["", "/", "a/../../b"])
def test_artifacts_stay_in_the_snapshot(script: Any, path: str) -> None:
    with pytest.raises(script.SnapshotError, match="unsafe artifact path"):
        script.artifact_target(path)


def test_leaks_in_binary_files_fail_the_snapshot(script: Any, writer: Any) -> None:
    writer.add("/chips", None, {"note": "s3cret-token-value"})
    writer.check_leaks()

    writer.add_artifact("projects/raw.nc", b"\x89HDF s3cret-token-value")
    with pytest.raises(script.SnapshotError, match=r"files/projects/raw\.nc"):
        writer.check_leaks()


@pytest.mark.parametrize(
    "name",
    [
        *("accessToken", "access_token", "X-Access-Token", "refreshTokens", "APIKey", "apiKey"),
        *("clientSecret", "DB_PASSWORD", "privateKey", "credentials", "Authorization", "jwt"),
    ],
)
def test_credential_fields_are_redacted_in_any_naming_style(script: Any, name: str) -> None:
    sanitizer = script.Sanitizer()
    assert sanitizer.json({name: "abc"}) == {name: "[redacted]"}
    assert sanitizer.json({name: [{"value": "abc", "uses": 2}]}) == {
        name: [{"value": "[redacted]", "uses": 2}]
    }


@pytest.mark.parametrize(
    "name", ["api_key_env", "max_output_tokens", "maxOutputTokens", "step_key", "tokenizer", "key"]
)
def test_other_fields_are_kept(script: Any, name: str) -> None:
    value = 8192 if "okens" in name else "value"
    assert script.Sanitizer().json({name: value}) == {name: value}


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        (
            "mongodb" + "://test:dummy-password@db:27017/",
            "mongodb://[redacted]@db:27017/",
        ),
        ("Authorization: Bearer abcdefgh12345678", "Authorization: Bearer [redacted]"),
        ("got eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", "got [redacted]"),
        ("key sk-proj-abcdefghij0123456789", "key [redacted]"),
        ("curl ?accessToken=abcdef123456&x=1", "curl ?accessToken=[redacted]&x=1"),
        ('{"api_key": "abcdef123456"}', '{"api_key": "[redacted]"}'),
        ("a token: none given", "a token: none given"),
        ("Authorization: Basic YWxpY2U6cHc=", "Authorization: Basic [redacted]"),
        ("Basic calibration, bearer credentials", "Basic calibration, bearer credentials"),
    ],
)
def test_credentials_inside_a_text_are_redacted(script: Any, text: str, clean: str) -> None:
    assert script.Sanitizer().text(text) == clean


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("/var/folders/ab/cdef/T/qdash/x.png", "/qdash/qdash/x.png"),
        ("/private/tmp/run/x.png", "/qdash/run/x.png"),
        ('File "/opt/venv/lib/a.py"', 'File "/qdash/venv/lib/a.py"'),
        ("/app/calib_data/a.nc", "/qdash/calib_data/a.nc"),
        ("file:///home/bob/x", "file:///qdash/x"),
        (r"C:\Users\bob\x", r"/qdash\x"),
        ("http://192.168.1.20:5714/x", "http://localhost/x"),
        ("https://lab.internal/x", "https://localhost/x"),
        ("projects/p1/data/fig.png", "projects/p1/data/fig.png"),
        ("config/app/plugins.yaml", "config/app/plugins.yaml"),
        ("https://oqtopus-team.github.io/qdash/", "https://oqtopus-team.github.io/qdash/"),
    ],
)
def test_host_locations_are_removed(script: Any, text: str, clean: str) -> None:
    assert script.Sanitizer().text(text) == clean


def test_text_artifacts_are_cleaned_and_binary_ones_checked(script: Any, writer: Any) -> None:
    writer.add_artifact("projects/fig.json", b'{"title": "/Users/alice/run"}')
    assert (writer.root / "files/projects/fig.json").read_text() == '{"title": "/qdash/run"}'
    writer.check_leaks()

    writer.add_artifact("projects/raw.nc", b"\x89HDF\x00/Users/alice/run\x00")
    with pytest.raises(script.SnapshotError, match=r"raw\.nc"):
        writer.check_leaks()


def test_demo_keeps_only_listed_account_and_project_fields(script: Any) -> None:
    user = {"user_id": "u", "username": "admin", "system_role": "admin", "email": "a@example.com"}
    assert script.for_demo("/auth/me", user) == {
        "user_id": "u",
        "username": "admin",
        "display_name": "Demo user",
        "system_role": "user",
    }

    project = {"project_id": "p", "name": "Lab", "description": "x", "tags": ["t"], "webhook": "x"}
    demo_project = {"project_id": "p", "name": "Lab", "description": None, "tags": []}
    assert script.for_demo("/projects/p", project) == demo_project
    assert script.for_demo("/projects", {"projects": [project], "extra": 1}) == {
        "projects": [demo_project],
        "total": 1,
    }
    member = {"username": "alice", "role": "owner", "display_name": "Alice", "organization": "Org"}
    assert script.for_demo("/projects/p/members", {"members": [member]})["members"] == [
        {"username": "alice", "role": "owner", "invited_by": None, "last_accessed_at": None}
    ]


def test_demo_turns_off_server_features(script: Any) -> None:
    config = script.for_demo(
        "/config/all",
        {
            "ui": {"task_files": {"default_backend": "qubex_emulator", "root": "/srv"}, "x": 1},
            "metrics": {"qubit_metrics": {"t1": {}}, "source": "/srv/metrics.yaml"},
            "agent": {"enabled": True, "chat_models": [{"base_url": "http://gpu"}]},
            "capabilities": {"mcp": {"available": True, "reason": None}},
            "deployment": {"host": "lab"},
        },
    )
    assert config["ui"] == {"task_files": {"default_backend": "qubex_emulator"}}
    assert config["metrics"] == {"qubit_metrics": {"t1": {}}}
    assert config["agent"] == {"enabled": False}
    assert config["capabilities"]["mcp"] == {"available": False, "reason": script.DEMO_REASON}
    assert "deployment" not in config

    agent = script.for_demo("/agent/config", {"enabled": True, "chat_models": [{"name": "m"}]})
    assert agent["enabled"] is False
    assert agent["chat_models"] == []


WEBP = b"RIFF\x00\xffWEBP"


@pytest.fixture
def recorder(script: Any, writer: Any) -> Any:
    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        skip = int(request.url.params.get("skip", 0))
        if path == "/task-results":
            return httpx.Response(200, json={"items": [skip], "total": 5})
        if path == "/forum/posts":
            return httpx.Response(200, json={"posts": [], "total": 0})
        if path == "/cooldowns":
            return httpx.Response(200, json={"cooldowns": [{"id": "c1"}]})
        if path == "/task-results/t1/figures/0":
            return httpx.Response(200, content=WEBP, headers={"content-type": "image/webp"})
        if path == "/task-results/t2/figures/0":
            svg = b"<svg><!-- /Users/alice/run --></svg>"
            return httpx.Response(200, content=svg, headers={"content-type": "image/svg+xml"})
        if path == "/provenance/lineage/t1:0:e1":
            return httpx.Response(200, json={"nodes": []})
        return httpx.Response(404, json={"detail": "missing"})

    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(answer))
    return script.Recorder(client, writer)


def test_recorder_follows_every_page(recorder: Any, writer: Any) -> None:
    recorder.pages("/task-results", {"status": None}, 2)

    assert list(writer.entries) == [
        "/task-results?limit=2",
        "/task-results?limit=2&skip=2",
        "/task-results?limit=2&skip=4",
    ]
    assert recorded(writer, "/task-results?limit=2&skip=4")["items"] == [4]


def test_only_an_empty_answer_holds_for_any_query(recorder: Any, writer: Any) -> None:
    recorder.try_get("/forum/posts", {"q": "x"}, record_as_any=True)
    recorder.try_get("/cooldowns", record_as_any=True)

    assert writer.entries["/forum/posts"]["anyQuery"] is True
    assert "anyQuery" not in writer.entries["/cooldowns"]


def test_a_missing_answer_is_skipped_only_when_optional(
    script: Any, recorder: Any, writer: Any
) -> None:
    assert recorder.try_get("/unknown") == {}
    assert recorder.missing == 1
    assert writer.entries == {}
    with pytest.raises(script.SnapshotError, match="GET /unknown: HTTP 404"):
        recorder.get("/unknown")


def test_recorder_encodes_entity_ids(recorder: Any, writer: Any) -> None:
    recorder.get("/provenance/lineage/t1:0:e1", {"max_depth": 1})
    assert list(writer.entries) == ["/provenance/lineage/t1:0:e1?max_depth=1"]


def test_recorder_keeps_images_as_files_of_their_type(recorder: Any, writer: Any) -> None:
    for task_id in ("t1", "t2", "missing"):
        recorder.try_image(f"/task-results/{task_id}/figures/0", {"variant": "thumbnail"})

    # A static host tells the media type of a file by its suffix.
    webp = writer.entries["/task-results/t1/figures/0?variant=thumbnail"]
    assert webp["contentType"] == "image/webp"
    assert webp["file"].endswith(".webp")
    assert (writer.root / webp["file"]).read_bytes() == WEBP
    svg = writer.entries["/task-results/t2/figures/0?variant=thumbnail"]
    assert svg["file"].endswith(".svg")
    assert (writer.root / svg["file"]).read_text() == "<svg><!-- /qdash/run --></svg>"
    assert recorder.missing == 1
    assert len(writer.entries) == 2


def test_task_results_record_latest_summaries_with_their_thumbnails(
    script: Any, writer: Any
) -> None:
    """The chip page reads summaries, cell thumbnails, and the selected result by its ID."""
    requested: list[str] = []
    # As sparse as a summary gets; `/latest` would list its figure paths.
    summary = {"task_id": "t9", "name": "CheckRabi", "figure_count": 1, "warnings": []}
    empty = {"task_id": None, "name": "CheckRabi", "figure_count": 0, "warnings": []}

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        requested.append(path)
        if path == "/task-files/settings":
            return httpx.Response(200, json={"default_backend": "qubex_emulator"})
        if path == "/task-files/tasks":
            return httpx.Response(200, json={"tasks": [{"name": "CheckRabi"}]})
        if path == "/task-results":
            return httpx.Response(200, json={"items": [], "total": 0})
        if path == "/task-results/qubits/latest/summary":
            return httpx.Response(200, json={"result": {"0": summary, "1": empty}})
        if path == "/task-results/couplings/latest/summary":
            return httpx.Response(200, json={"result": {"0-1": empty}})
        if path == "/task-results/t9/figures/0":
            return httpx.Response(200, content=WEBP, headers={"content-type": "image/webp"})
        if path == "/tasks/t9/result":
            return httpx.Response(200, json={"task_id": "t9"})
        return httpx.Response(404, json={"detail": "missing"})

    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(answer))
    recorder = script.Recorder(client, writer)
    # No recorded execution lists t9, yet the inspector can open it.
    details = script.record_task_results(recorder, "c", ["0", "1"], [], [])

    assert details == [{"task_id": "t9"}]
    assert "/task-results/qubits/latest" not in requested
    assert "/task-results/qubits/latest/summary?chip_id=c&task=CheckRabi" in writer.entries
    assert "/task-results/t9/figures/0?variant=thumbnail" in writer.entries
    assert "/task-results/t9/figures/0?variant=preview" in writer.entries
    # Only the answer without a result holds for other tasks too.
    assert "/task-results/qubits/latest/summary" not in writer.entries
    assert writer.entries["/task-results/couplings/latest/summary"]["anyQuery"] is True


def test_task_results_record_every_figure_of_every_recorded_result(
    script: Any, writer: Any
) -> None:
    """Browsing shows each figure of any result, in an older execution as well as the latest."""
    requested: list[str] = []
    figures = {"old": 3, "new": 1, "plain": 0}
    latest = {"task_id": "new", "name": "CheckRabi", "figure_count": 1}
    # A latest result whose detail is gone still shows its first figure in a chip cell.
    orphan = {"task_id": "orphan", "name": "CheckRabi", "figure_count": 2}

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        requested.append(f"{path}?{request.url.query.decode()}")
        if path == "/task-files/settings":
            return httpx.Response(200, json={})
        if path == "/task-files/tasks":
            return httpx.Response(200, json={"tasks": []})
        if path == "/task-results":
            return httpx.Response(200, json={"items": [], "total": 0})
        if path == "/task-results/qubits/latest/summary":
            return httpx.Response(200, json={"result": {"0": latest, "1": orphan}})
        _, _, task_id, *_ = [*path.split("/"), "", ""]
        if path == f"/tasks/{task_id}/result" and task_id in figures:
            paths = [f"/tmp/{task_id}/{index}.png" for index in range(figures[task_id])]
            return httpx.Response(200, json={"task_id": task_id, "figure_path": paths})
        if path.startswith(f"/task-results/{task_id}/figures/"):
            return httpx.Response(200, content=WEBP, headers={"content-type": "image/webp"})
        return httpx.Response(404, json={"detail": "missing"})

    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(answer))
    recorder = script.Recorder(client, writer)
    executions = [{"task": [{"task_id": "old", "name": "CheckRabi"}, {"task_id": "plain"}]}]
    script.record_task_results(recorder, "c", ["0"], [], executions)

    figure_keys = [key for key in writer.entries if "/figures/" in key]
    assert figure_keys == [
        *(
            f"/task-results/old/figures/{index}?variant={variant}"
            for index in range(3)
            for variant in ("thumbnail", "preview")
        ),
        "/task-results/new/figures/0?variant=thumbnail",
        "/task-results/new/figures/0?variant=preview",
        "/task-results/orphan/figures/0?variant=thumbnail",
        "/task-results/orphan/figures/0?variant=preview",
        "/task-results/orphan/figures/1?variant=thumbnail",
        "/task-results/orphan/figures/1?variant=preview",
    ]
    figure_requests = [key for key in requested if "/figures/" in key]
    assert len(figure_requests) == len(set(figure_requests))


def test_task_results_record_the_figures_an_execution_lists_without_their_detail(
    script: Any, writer: Any
) -> None:
    """An older result keeps its figures when its detail cannot be read."""

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        if path == "/task-files/settings":
            return httpx.Response(200, json={})
        if path in ("/task-files/tasks", "/task-results"):
            return httpx.Response(200, json={"tasks": [], "items": [], "total": 0})
        if path.startswith(("/task-results/many/figures/", "/task-results/one/figures/")):
            return httpx.Response(200, content=WEBP, headers={"content-type": "image/webp"})
        # Every `/tasks/{task_id}/result` fails.
        return httpx.Response(500, json={"detail": "broken"})

    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(answer))
    recorder = script.Recorder(client, writer)
    tasks = [
        {"task_id": "many", "name": "CheckRabi", "figure_path": ["/tmp/a.png", "/tmp/b.png"]},
        # An execution may name a single figure as a string.
        {"task_id": "one", "name": "CheckT1", "figure_path": "/tmp/c.png"},
        {"task_id": "none", "name": "CheckT2", "figure_path": ""},
    ]
    details = script.record_task_results(recorder, "c", [], [], [{"task": tasks}])

    assert details == []
    assert [key for key in writer.entries if "/figures/" in key] == [
        "/task-results/many/figures/0?variant=thumbnail",
        "/task-results/many/figures/0?variant=preview",
        "/task-results/many/figures/1?variant=thumbnail",
        "/task-results/many/figures/1?variant=preview",
        "/task-results/one/figures/0?variant=thumbnail",
        "/task-results/one/figures/0?variant=preview",
    ]


def test_executions_record_their_details_and_graphs(script: Any, writer: Any) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        if path == "/executions":
            listed = [{"execution_id": "e1"}, {"execution_id": "e2"}]
            return httpx.Response(200, json={"executions": listed, "total": 2})
        return httpx.Response(200, json={"path": path})

    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(answer))
    details = script.record_executions(script.Recorder(client, writer), "64Q", [])

    assert details == [{"path": "/executions/e1"}, {"path": "/executions/e2"}]
    for execution_id in ("e1", "e2"):
        # The UI asks for these with parameters that the demo ignores.
        assert f"/executions/{execution_id}/graph" in writer.entries
    assert {"include_qids", "include_tasks"} <= set(script.IGNORED_PARAMS["*"])


def test_recorder_joins_the_pages_of_a_list_the_ui_filters(recorder: Any, writer: Any) -> None:
    recorder.all_items("/task-results", {"chip_id": "c"}, 1)

    assert list(writer.entries) == ["/task-results"]
    assert recorded(writer, "/task-results")["items"] == [0, 1, 2, 3, 4]
    assert recorded(writer, "/task-results")["total"] == 5


def test_records_the_metric_series_the_history_modals_read(script: Any, writer: Any) -> None:
    answers: dict[str, Any] = {
        "/chips/c": {},
        "/chips/c/dates": {"data": []},
        "/chips/c/muxes": {"muxes": {}},
        "/chips/c/qubits": {"qubits": []},
        "/chips/c/couplings": {"couplings": []},
        "/metrics/chips/c/metrics": {
            "qubit_metrics": {"t1": {"0": {}}},
            "coupling_metrics": {"zx90_gate_fidelity": {"0-1": {}}},
        },
        "/metrics/chips/c/qubits/0/series": {"points": []},
        "/metrics/chips/c/couplings/0-1/series": {"points": []},
    }

    def answer(request: httpx.Request) -> httpx.Response:
        body = answers.get(request.url.path.removeprefix("/api"))
        return httpx.Response(404 if body is None else 200, json=body)

    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(answer))
    script.record_chip(script.Recorder(client, writer), "c")

    assert [key for key in writer.entries if "/series" in key or "/history" in key] == [
        "/metrics/chips/c/qubits/0/series?limit=100&metric=t1&within_days=365",
        "/metrics/chips/c/couplings/0-1/series?limit=100&metric=zx90_gate_fidelity&within_days=365",
    ]


class FakeCalibrationServer:
    """Answers the workflow API; each execution completes on its ``reads_to_complete``-th read.

    Each run's session answers ``session`` with HTTP ``session_status_code``.
    """

    def __init__(
        self,
        reads_to_complete: int,
        session: str = "closed",
        session_status_code: int = 200,
    ) -> None:
        self.reads_to_complete = reads_to_complete
        self.session = session
        self.session_status_code = session_status_code
        self.calls: list[str] = []
        self.reads: dict[str, int] = {}
        self.started = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api")
        self.calls.append(f"{request.method} {path}")
        if path == "/flows/templates/qubex_emulator_calibration":
            body = {"description": "d", "code": "c", "function_name": "f"}
            return httpx.Response(200, json=body)
        if path == "/flows":
            return httpx.Response(201, json={})
        if path == "/flows/qubex_emulator_calibration/execute":
            self.started += 1
            run = {"execution_id": f"e{self.started}", "calibration_session_id": f"s{self.started}"}
            return httpx.Response(200, json=run)
        if path.startswith("/executions/"):
            execution_id = path.removeprefix("/executions/")
            self.reads[execution_id] = self.reads.get(execution_id, 0) + 1
            done = self.reads[execution_id] >= self.reads_to_complete
            return httpx.Response(200, json={"status": "completed" if done else "running"})
        if path.startswith("/calibration-sessions/"):
            return httpx.Response(self.session_status_code, json={"status": self.session})
        return httpx.Response(404, json={"detail": "missing"})


@pytest.fixture
def fake_clock(script: Any, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(script.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(script.time, "sleep", sleep)
    return now


def test_calibration_runs_one_after_another(script: Any, fake_clock: list[float]) -> None:
    server = FakeCalibrationServer(reads_to_complete=2)
    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(server))

    script.run_calibration(client, timeout=900)

    assert script.DEFAULT_CALIBRATION_RUNS == 3
    assert server.calls.count("POST /flows") == 1
    # Each run starts only after the previous one completed and closed its session.
    assert server.calls[2:] == [
        call
        for number in (1, 2, 3)
        for call in (
            "POST /flows/qubex_emulator_calibration/execute",
            f"GET /executions/e{number}",
            f"GET /executions/e{number}",
            f"GET /calibration-sessions/s{number}",
        )
    ]


def test_calibration_runs_share_one_timeout(script: Any, fake_clock: list[float]) -> None:
    # Each run needs two polls of 2 s, so the second run outlasts 5 s given to all runs.
    server = FakeCalibrationServer(reads_to_complete=3)
    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(server))

    with pytest.raises(script.SnapshotError, match="execution e2 is still running"):
        script.run_calibration(client, timeout=5, runs=3)
    assert server.started == 2


def test_no_run_starts_after_the_shared_timeout(script: Any, fake_clock: list[float]) -> None:
    # The first run completes on a read after the 3 s given to all runs have passed.
    server = FakeCalibrationServer(reads_to_complete=3)
    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(server))

    with pytest.raises(script.SnapshotError, match="no time left to start run 2 of 3"):
        script.run_calibration(client, timeout=3, runs=3)
    assert server.started == 1


@pytest.mark.parametrize(
    ("timeout", "closes_by"),
    [
        # The shared timeout ends the wait before the session's own limit.
        (5, 5),
        (900, 2 + 60),
    ],
)
def test_a_session_that_stays_open_stops_the_runs(
    script: Any, fake_clock: list[float], timeout: float, closes_by: float
) -> None:
    server = FakeCalibrationServer(reads_to_complete=2, session="open")
    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(server))

    with pytest.raises(script.SnapshotError, match="session s1 of execution e1 is still open"):
        script.run_calibration(client, timeout=timeout, runs=3)
    assert server.started == 1
    assert closes_by < fake_clock[0] <= closes_by + script.POLL_SECONDS


def test_a_session_that_cannot_be_read_stops_the_runs(script: Any, fake_clock: list[float]) -> None:
    server = FakeCalibrationServer(reads_to_complete=2, session_status_code=500)
    client = httpx.Client(base_url="http://test/api", transport=httpx.MockTransport(server))

    with pytest.raises(
        script.SnapshotError, match="reading the calibration session failed: HTTP 500"
    ):
        script.run_calibration(client, timeout=900, runs=3)
    assert server.started == 1


def test_runs_option_sets_how_often_the_workflow_runs(
    script: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.parse_args([]).runs == script.DEFAULT_CALIBRATION_RUNS
    assert script.parse_args(["--runs", "5"]).runs == 5
    for runs in ("0", "-1"):
        with pytest.raises(SystemExit):
            script.parse_args(["--runs", runs])
        assert "--runs must be at least 1" in capsys.readouterr().err


def test_replaces_only_a_directory_marked_as_a_snapshot(script: Any, tmp_path: Path) -> None:
    script.check_output_dir(tmp_path / "new")
    script.check_output_dir(tmp_path)
    (tmp_path / "notes.txt").write_text("keep")
    # Many tools write a manifest.json, so the name alone proves nothing.
    for manifest in (None, "{}", '{"version": 1, "entries": {}}', "[]", "not JSON"):
        if manifest is not None:
            (tmp_path / "manifest.json").write_text(manifest)
        with pytest.raises(script.SnapshotError, match="demo snapshot"):
            script.check_output_dir(tmp_path)
    assert (tmp_path / "notes.txt").read_text() == "keep"

    (tmp_path / "manifest.json").write_text('{"schema": "qdash-demo-snapshot-v1"}')
    script.check_output_dir(tmp_path)


EXTERNAL = ["--base-url", "http://lab:5714"]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--token", "x"], "--token needs --base-url"),
        (["--allow-external-server"], "--allow-external-server needs --base-url"),
        ([*EXTERNAL, "--output-dir", "review"], "pass --allow-external-server"),
        ([*EXTERNAL, "--allow-external-server"], "outside ui/.demo-data"),
    ],
)
def test_an_external_server_needs_an_explicit_choice(
    script: Any, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    with pytest.raises(SystemExit):
        script.parse_args(argv)
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    "directory",
    [
        *("ui/.demo-data", "ui/.demo-data/review", "ui/public", "ui/public/demo-data"),
        "ui/src/../public/demo-data",
    ],
)
def test_an_external_snapshot_stays_out_of_published_directories(
    script: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    directory: str,
) -> None:
    argv = [*EXTERNAL, "--allow-external-server", "--output-dir"]
    monkeypatch.chdir(script.REPO_ROOT)
    for output_dir in (directory, str(script.REPO_ROOT / directory)):
        with pytest.raises(SystemExit):
            script.parse_args([*argv, output_dir])
        assert "outside ui/.demo-data" in capsys.readouterr().err

    # A sibling that only shares the prefix of the name is not published.
    script.parse_args([*argv, "ui/.demo-data-review"])


def test_an_external_snapshot_warns_against_publishing(
    script: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setattr(script, "external_server", lambda *_args: "server")
    monkeypatch.setattr(script, "write_snapshot", lambda *_args: None)
    monkeypatch.setattr(script, "temporary_server", lambda: pytest.fail("started a server"))

    argv = [*EXTERNAL, "--allow-external-server", "--output-dir", str(tmp_path / "review")]
    with caplog.at_level("WARNING"):
        assert script.main(argv) == 0
    assert "Do not publish it" in caplog.text
