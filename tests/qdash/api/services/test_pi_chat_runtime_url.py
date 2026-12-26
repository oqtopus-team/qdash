"""``PI_AGENT_RUNTIME_URL`` as the API joins request paths to it."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from qdash.api.services.agent.pi_chat.config import DEFAULT_RUNTIME_URL, resolve_runtime_url
from qdash.common.capabilities import agent_runtime_url_problem


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://127.0.0.1:8002/", "http://127.0.0.1:8002"),
        ("http://127.0.0.1:8002//", "http://127.0.0.1:8002"),
        (" http://127.0.0.1:8002/ ", "http://127.0.0.1:8002"),
        ("http://127.0.0.1:8002", "http://127.0.0.1:8002"),
        ("https://runtime.example.com/", "https://runtime.example.com"),
    ],
)
def test_a_trailing_slash_never_doubles_the_path(value: str, expected: str) -> None:
    url = resolve_runtime_url({"PI_AGENT_RUNTIME_URL": value})
    assert url == expected
    assert f"{url}/chat".count("//") == 1


def test_validate_and_the_api_accept_the_same_trailing_slash() -> None:
    assert agent_runtime_url_problem("http://127.0.0.1:8002/") is None


@pytest.mark.parametrize(
    "environ", [{}, {"PI_AGENT_RUNTIME_URL": ""}, {"PI_AGENT_RUNTIME_URL": " "}]
)
def test_an_unset_or_blank_url_is_the_compose_default(environ: dict[str, str]) -> None:
    assert resolve_runtime_url(environ) == DEFAULT_RUNTIME_URL


def test_the_module_url_is_read_without_its_trailing_slash() -> None:
    """``RUNTIME_URL`` is what every request of the API is built from."""
    probe = (
        "from qdash.api.services.agent.pi_chat import RUNTIME_URL\n"
        "from qdash.api.services.agent.pi_evaluation_service import RUNTIME_URL as EVALUATION\n"
        "print(f'{RUNTIME_URL}/chat', f'{EVALUATION}/evaluate')"
    )
    environ = {**os.environ, "PI_AGENT_RUNTIME_URL": "http://127.0.0.1:8002/"}
    result = subprocess.run(  # noqa: S603 - this interpreter with a fixed probe
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, env=environ
    )
    assert result.stdout.split() == [
        "http://127.0.0.1:8002/chat",
        "http://127.0.0.1:8002/evaluate",
    ]
