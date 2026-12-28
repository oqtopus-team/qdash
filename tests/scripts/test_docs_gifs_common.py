"""Demo-user cleanup in the docs GIF macro helpers."""

import asyncio
import contextlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

LIB = Path(__file__).resolve().parents[2] / "scripts/docs_gifs/lib"


def _load() -> ModuleType:
    # common imports its sibling gif module by name, as the macros do through PYTHONPATH.
    sys.path.insert(0, str(LIB))
    try:
        spec = importlib.util.spec_from_file_location("docs_gifs_common", LIB / "common.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(LIB))
    return module


common = _load()


class FakeApi:
    """In-memory stand-in for the admin API: a user list, register and delete."""

    def __init__(self, users: set[str]) -> None:
        self.users = users
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, path: str, payload: Any = None, headers: Any = None) -> Any:
        self.calls.append((method, path))
        if method == "GET":
            return {"users": [{"username": name} for name in sorted(self.users)]}
        if method == "POST":
            self.users.add(payload["username"])
        elif method == "DELETE":
            self.users.discard(path.rsplit("/", 1)[1])
        return None


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi({"admin"})
    monkeypatch.setattr(common.ApiClient, "admin", classmethod(lambda cls, env: fake))
    return fake


def test_scratch_user_refuses_an_existing_account(api: FakeApi) -> None:
    api.users.add("john-smith")

    with pytest.raises(SystemExit, match="already exists"), common.scratch_user({}, "john-smith"):
        pytest.fail("the body must not run")

    assert api.users == {"admin", "john-smith"}
    assert not any(method == "DELETE" for method, _ in api.calls)


def test_scratch_user_deletes_the_account_created_on_screen(api: FakeApi) -> None:
    with common.scratch_user({}, "john-smith"):
        api.users.add("john-smith")

    assert api.users == {"admin"}


def test_scratch_user_registers_and_deletes_even_when_recording_fails(api: FakeApi) -> None:
    registered: list[bool] = []

    def failing_recording() -> None:
        registered.append("john-smith" in api.users)
        raise RuntimeError("recording failed")

    with pytest.raises(RuntimeError), common.scratch_user({}, "john-smith", register={}):
        failing_recording()

    assert registered == [True]
    assert api.users == {"admin"}


def test_scratch_user_skips_delete_when_nothing_was_created(api: FakeApi) -> None:
    with common.scratch_user({}, "john-smith"):
        pass

    assert not any(method == "DELETE" for method, _ in api.calls)


class FakeProjects:
    """In-memory stand-in for the project endpoints."""

    def __init__(self) -> None:
        self.projects: list[dict[str, str]] = []
        self.fail_create = False

    def request(self, method: str, path: str, payload: Any = None, headers: Any = None) -> Any:
        if method == "POST":
            self.projects.append(
                {"project_id": "new", "name": payload["name"], "owner_username": "admin"}
            )
            if self.fail_create:
                raise SystemExit("POST /projects timed out")
        elif method == "DELETE":
            self.projects = [p for p in self.projects if not path.endswith(p["project_id"])]
        return {"projects": list(self.projects)}


@pytest.mark.parametrize("fail_create", [False, True])
def test_scratch_project_is_deleted_also_after_a_late_failure(
    monkeypatch: pytest.MonkeyPatch, fail_create: bool
) -> None:
    fake = FakeProjects()
    fake.fail_create = fail_create
    monkeypatch.setattr(common.ApiClient, "admin", classmethod(lambda cls, env: fake))

    with (
        contextlib.suppress(SystemExit),
        common.scratch_project({"QDASH_ADMIN_USERNAME": "admin"}, "Fridge", "demo"),
    ):
        assert len(fake.projects) == 1

    assert fake.projects == []


def test_scratch_project_keeps_an_existing_project(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeProjects()
    fake.projects = [{"project_id": "old", "name": "Fridge", "owner_username": "admin"}]
    monkeypatch.setattr(common.ApiClient, "admin", classmethod(lambda cls, env: fake))

    with common.scratch_project({"QDASH_ADMIN_USERNAME": "admin"}, "Fridge", "demo"):
        pass

    assert [p["project_id"] for p in fake.projects] == ["old"]


def test_retries_only_failures_a_busy_stack_recovers_from() -> None:
    answers: list[Any] = [TimeoutError("busy"), SystemExit("GET / failed with 503: busy"), "ok"]

    def call() -> Any:
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    assert common.with_retries(call, pause_s=0) == "ok"
    answers.append(SystemExit("GET / failed with 403: no"))
    with pytest.raises(SystemExit, match="403"):
        common.with_retries(call, pause_s=0)


class FakeBanner:
    """Locator stand-in that matches ``texts``."""

    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.first = self

    def locator(self, _: str) -> "FakeBanner":
        return self

    def filter(self, *, visible: bool) -> "FakeBanner":
        assert visible
        return self

    async def count(self) -> int:
        return len(self.texts)

    async def inner_text(self) -> str:
        return self.texts[0]


def test_an_error_banner_fails_the_recording() -> None:
    asyncio.run(common.check_no_error(FakeBanner([])))
    with pytest.raises(SystemExit, match="Failed to load CheckRabi"):
        asyncio.run(common.check_no_error(FakeBanner(["Failed to load CheckRabi data"])))
