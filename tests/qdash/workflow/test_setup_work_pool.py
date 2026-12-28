"""The worker's work pool is resolved from its arguments and created when missing."""

from __future__ import annotations

import sys
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from qdash.workflow import setup_work_pool as pool_setup


class _ObjectNotFoundError(Exception):
    """Stand-in for Prefect's ObjectNotFound (conftest stubs Prefect)."""


class _ObjectAlreadyExistsError(Exception):
    """Stand-in for Prefect's ObjectAlreadyExists."""


class _ClientCtx:
    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_exc: object) -> bool:
        return False


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A Prefect client stand-in with plain Prefect errors and schema."""
    # Replace the module: undoing setattr on the shared MagicMock deletes the attribute for good.
    exceptions = SimpleNamespace(
        ObjectNotFound=_ObjectNotFoundError, ObjectAlreadyExists=_ObjectAlreadyExistsError
    )
    monkeypatch.setitem(sys.modules, "prefect.exceptions", exceptions)
    monkeypatch.setattr(pool_setup, "WorkPoolCreate", lambda **fields: fields)
    fake = SimpleNamespace(
        read_work_pool=AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4())),
        create_work_pool=AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4())),
    )
    monkeypatch.setattr(pool_setup, "get_client", lambda: _ClientCtx(fake))
    return fake


@pytest.fixture(autouse=True)
def no_pool_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QDASH_WORK_POOL", raising=False)


def test_resolve_defaults_to_the_user_flows_pool() -> None:
    assert pool_setup.resolve_work_pool() == "user-flows-pool"


def test_resolve_prefers_the_argument_over_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDASH_WORK_POOL", " lab-pool ")

    assert pool_setup.resolve_work_pool() == "lab-pool"
    assert pool_setup.resolve_work_pool("other") == "other"


@pytest.mark.parametrize("name", ["Lab", "lab pool", "-lab"])
def test_resolve_rejects_an_invalid_pool_name(name: str) -> None:
    with pytest.raises(ValueError, match="Invalid work pool name"):
        pool_setup.resolve_work_pool(name)


@pytest.mark.asyncio
async def test_an_existing_pool_is_left_alone(client: Any) -> None:
    await pool_setup.setup_work_pool("lab-pool")

    client.read_work_pool.assert_awaited_once_with("lab-pool")
    client.create_work_pool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_missing_pool_is_created_as_a_process_pool(client: Any) -> None:
    client.read_work_pool.side_effect = _ObjectNotFoundError()

    await pool_setup.setup_work_pool("lab-pool")

    client.create_work_pool.assert_awaited_once_with(
        {"name": "lab-pool", "type": "process", "description": "Work pool for user-defined flows"}
    )


@pytest.mark.asyncio
async def test_a_pool_created_concurrently_is_fine(client: Any) -> None:
    client.read_work_pool.side_effect = _ObjectNotFoundError()
    client.create_work_pool.side_effect = _ObjectAlreadyExistsError()

    await pool_setup.setup_work_pool()

    client.read_work_pool.assert_awaited_once_with("user-flows-pool")


def test_main_creates_the_pool_named_on_the_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDASH_WORK_POOL", "from-env")
    setup = AsyncMock()
    monkeypatch.setattr(pool_setup, "setup_work_pool", setup)

    pool_setup.main(["--pool", "lab-pool"])
    pool_setup.main([])

    assert [call.args for call in setup.await_args_list] == [("lab-pool",), ("from-env",)]
