"""Create-then-delete behavior of the demo chip used by the docs GIF macros."""

import contextlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2] / "scripts/docs_gifs"


def _load() -> ModuleType:
    # demo_chip imports common by name, as the macros do through PYTHONPATH.
    sys.path.insert(0, str(ROOT / "lib"))
    try:
        path = ROOT / "lib/demo_chip.py"
        spec = importlib.util.spec_from_file_location("docs_gifs_demo_chip", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / "lib"))
    return module


demo = _load()
ENV = {"QDASH_ADMIN_USERNAME": "admin"}


class FakeApi:
    """In-memory stand-in for the chip, cryostat, cool-down and metrics endpoints."""

    def __init__(self) -> None:
        self.chips: dict[str, str | None] = {}
        self.cryostats: set[str] = set()
        self.cooldowns: dict[str, list[str]] = {}
        self.ended: set[str] = set()
        self.results = False
        self.writes: list[str] = []
        self.fail_on: str | None = None
        self.fail_after: str | None = None

    def request(self, method: str, path: str, payload: Any = None, *, headers: Any = None) -> Any:
        if method == "GET":
            return self._get(path)
        if f"{method} {path}" == self.fail_on:
            raise SystemExit("API failed")
        self.writes.append(f"{method} {path}")
        try:
            self._write(method, path, payload)
        except (KeyError, ValueError):
            raise SystemExit(f"{method} {path} failed with 404: not found") from None
        if f"{method} {path}" == self.fail_after:
            raise SystemExit("API failed")
        return None

    def _write(self, method: str, path: str, payload: Any) -> None:
        parts = path.split("?", maxsplit=1)[0].strip("/").split("/")
        if method == "DELETE":
            if parts[0] == "chips":
                del self.chips[parts[1]]
            elif parts[0] == "cryostats":
                self.cryostats.remove(parts[1])
            elif len(parts) == 4:
                self.cooldowns[parts[1]].remove(parts[3])
                if self.chips.get("64Q") == parts[1]:
                    self.chips["64Q"] = None
            else:
                del self.cooldowns[parts[1]]
        elif path == "/chips":
            self.chips[payload["chip_id"]] = None
        elif path == "/cryostats":
            self.cryostats.add(payload["cryo_id"])
        elif path == "/cooldowns":
            self.cooldowns[payload["cooldown_id"]] = list(payload["chip_ids"])
            if payload["ended_at"]:
                self.ended.add(payload["cooldown_id"])
            # Naming a chip here also sets its current cool-down, to none for an ended one.
            for chip_id in payload["chip_ids"]:
                self.chips[chip_id] = None if payload["ended_at"] else payload["cooldown_id"]
        else:
            self.cooldowns[parts[1]].append(parts[3])
            if parts[1] not in self.ended:
                self.chips["64Q"] = parts[1]

    def _get(self, path: str) -> Any:
        if path.startswith("/task-results"):
            return {"items": [{}] if self.results else []}
        if path == "/chips":
            return {"chips": [{"chip_id": chip_id} for chip_id in self.chips]}
        if path.startswith("/chips/"):
            return {"current_cooldown_id": self.chips["64Q"]}
        if path == "/cryostats":
            return {"cryostats": [{"cryo_id": cryo_id} for cryo_id in self.cryostats]}
        if path == "/cooldowns":
            return {
                "cooldowns": [
                    {"cooldown_id": key, "chip_ids": chips} for key, chips in self.cooldowns.items()
                ]
            }
        return {"qubit_metrics": {"qubit_frequency": {"0": {}}} if self.results else {}}

    def state(self) -> tuple[Any, ...]:
        return dict(self.chips), set(self.cryostats), dict(self.cooldowns), self.results


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi()

    def run_in_worker(container: str, code: str, payload: dict[str, Any]) -> None:
        fake.results = demo.INSERT_CODE in code

    monkeypatch.setattr(demo.ApiClient, "admin", classmethod(lambda cls, env: fake))
    monkeypatch.setattr(demo, "service_container", lambda env, service: service)
    monkeypatch.setattr(demo, "run_in_worker", run_in_worker)
    return fake


def test_creates_everything_on_a_fresh_project_and_deletes_it(api: FakeApi) -> None:
    before = api.state()

    with demo.demo_chip(ENV, "project"):
        assert api.chips == {"64Q": "CD-2026-10B"}
        assert set(api.cooldowns) == {"CD-2026-10A", "CD-2026-10B"}
        assert api.results

    assert api.state() == before


def test_deletes_everything_when_recording_fails(api: FakeApi) -> None:
    before = api.state()

    with pytest.raises(RuntimeError), demo.demo_chip(ENV, "project"):
        raise RuntimeError("recording failed")

    assert api.state() == before


def test_deletes_earlier_steps_when_setup_fails(api: FakeApi) -> None:
    before = api.state()
    api.fail_on = "POST /cooldowns"

    with pytest.raises(SystemExit, match="API failed"), demo.demo_chip(ENV, "project"):
        pytest.fail("the body must not run")

    assert api.state() == before


@pytest.mark.parametrize("step", ["POST /chips", "POST /cryostats", "POST /cooldowns"])
def test_deletes_a_record_whose_create_request_failed_late(api: FakeApi, step: str) -> None:
    before = api.state()
    api.fail_after = step

    with pytest.raises(SystemExit, match="API failed"), demo.demo_chip(ENV, "project"):
        pytest.fail("the body must not run")

    assert api.state() == before


def test_keeps_the_current_cooldown_of_an_existing_chip(api: FakeApi) -> None:
    api.chips = {"64Q": "CD-2026-10B"}
    api.cooldowns = {"CD-2026-10B": ["64Q"]}
    api.results = True
    before = api.state()

    with demo.demo_chip(ENV, "project"):
        assert set(api.cooldowns) == {"CD-2026-10A", "CD-2026-10B"}

    assert api.state() == before


def test_continues_cleanup_when_one_delete_fails(api: FakeApi) -> None:
    api.fail_on = "DELETE /cooldowns/CD-2026-10B"

    with contextlib.suppress(SystemExit), demo.demo_chip(ENV, "project"):
        pass

    assert set(api.cooldowns) == {"CD-2026-10B"}
    assert not api.chips
    assert not api.results


def test_leaves_existing_records_untouched(api: FakeApi) -> None:
    api.chips = {"64Q": "CD-2026-10B"}
    api.cryostats = {"dr-demo"}
    api.cooldowns = {"CD-2026-10A": ["64Q"], "CD-2026-10B": ["64Q"]}
    api.results = True

    with demo.demo_chip(ENV, "project"):
        pass

    assert api.writes == []


@pytest.mark.parametrize(
    ("current", "results", "message"),
    [("CD-OTHER", True, "is in cool-down"), (None, False, "has no qubit_frequency results")],
)
def test_refuses_an_unsuitable_existing_chip_before_writing(
    api: FakeApi, current: str | None, results: bool, message: str
) -> None:
    api.chips = {"64Q": current}
    api.results = results

    with pytest.raises(SystemExit, match=message), demo.demo_chip(ENV, "project"):
        pytest.fail("the body must not run")

    assert api.writes == []


def test_service_container_follows_the_published_ui_port(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def docker(*args: str, stdin: str | None = None) -> str:
        calls.append(args)
        return "docs-gif\n" if "publish=5734" in args else "abc123\n"

    monkeypatch.setattr(demo, "_docker", docker)

    assert demo.service_container({"UI_PORT": "5734"}, "api") == "abc123"
    assert "label=com.docker.compose.project=docs-gif" in calls[1]


@pytest.mark.parametrize("has_results", [True, False])
def test_task_results_add_the_demo_chip_only_when_missing(api: FakeApi, has_results: bool) -> None:
    api.results = has_results

    with demo.demo_task_results(ENV, "project"):
        assert api.results
        assert ("64Q" in api.chips) is not has_results

    assert not api.chips
